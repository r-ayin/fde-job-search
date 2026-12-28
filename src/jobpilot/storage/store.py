"""统一 SQLite WAL 岗位与投递状态存储（替代散落 57 份 JSON 文件）。"""

import csv
import io
import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..models import JobPosting, normalize_job

_LOCK = threading.RLock()


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


class JobStore:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.ensure_schema()

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=15)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.row_factory = sqlite3.Row
        return conn

    def ensure_schema(self) -> None:
        with _LOCK, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    uid TEXT PRIMARY KEY,
                    eid TEXT,
                    source TEXT NOT NULL,
                    url TEXT,
                    title TEXT NOT NULL,
                    company TEXT NOT NULL,
                    hr TEXT,
                    salary TEXT,
                    salary_min_k REAL,
                    salary_max_k REAL,
                    locations TEXT,
                    experience TEXT,
                    education TEXT,
                    employment_type TEXT,
                    tags TEXT,
                    jd TEXT,
                    published_at TEXT,
                    status TEXT NOT NULL DEFAULT 'collected',
                    match_score REAL,
                    match_grade TEXT,
                    match_report TEXT,
                    draft_message TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_score ON jobs(match_score DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_company ON jobs(company)")

    def upsert_many(self, items: List[Any]) -> int:
        now = _now_iso()
        count = 0
        with _LOCK, self._connect() as conn:
            for item in items:
                job = item if isinstance(item, JobPosting) else normalize_job(item)
                conn.execute(
                    """
                    INSERT INTO jobs (
                        uid, eid, source, url, title, company, hr, salary,
                        salary_min_k, salary_max_k, locations, experience, education,
                        employment_type, tags, jd, published_at, status,
                        match_score, match_grade, match_report, draft_message,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(uid) DO UPDATE SET
                        eid=COALESCE(NULLIF(excluded.eid, ''), jobs.eid),
                        url=COALESCE(NULLIF(excluded.url, ''), jobs.url),
                        title=COALESCE(NULLIF(excluded.title, ''), jobs.title),
                        company=COALESCE(NULLIF(excluded.company, ''), jobs.company),
                        hr=COALESCE(NULLIF(excluded.hr, ''), jobs.hr),
                        salary=COALESCE(NULLIF(excluded.salary, ''), jobs.salary),
                        salary_min_k=COALESCE(excluded.salary_min_k, jobs.salary_min_k),
                        salary_max_k=COALESCE(excluded.salary_max_k, jobs.salary_max_k),
                        locations=CASE WHEN excluded.locations != '[]' THEN excluded.locations ELSE jobs.locations END,
                        experience=COALESCE(NULLIF(excluded.experience, ''), jobs.experience),
                        education=COALESCE(NULLIF(excluded.education, ''), jobs.education),
                        tags=CASE WHEN excluded.tags != '[]' THEN excluded.tags ELSE jobs.tags END,
                        jd=COALESCE(NULLIF(excluded.jd, ''), jobs.jd),
                        published_at=COALESCE(NULLIF(excluded.published_at, ''), jobs.published_at),
                        match_score=COALESCE(excluded.match_score, jobs.match_score),
                        match_grade=COALESCE(NULLIF(excluded.match_grade, ''), jobs.match_grade),
                        match_report=COALESCE(excluded.match_report, jobs.match_report),
                        draft_message=COALESCE(NULLIF(excluded.draft_message, ''), jobs.draft_message),
                        updated_at=excluded.updated_at
                    """,
                    (
                        job.uid, job.eid, job.source, job.url, job.title, job.company, job.hr,
                        job.salary, job.salary_min_k, job.salary_max_k,
                        json.dumps(job.locations, ensure_ascii=False),
                        job.experience, job.education, job.employment_type,
                        json.dumps(job.tags, ensure_ascii=False),
                        job.jd, job.published_at, job.status,
                        job.match_score, job.match_grade,
                        json.dumps(job.match_report, ensure_ascii=False) if job.match_report else None,
                        job.draft_message, now, now,
                    ),
                )
                count += 1
        return count

    def _row_to_job(self, row: sqlite3.Row) -> JobPosting:
        d = dict(row)
        d["locations"] = json.loads(d["locations"] or "[]")
        d["tags"] = json.loads(d["tags"] or "[]")
        d["match_report"] = json.loads(d["match_report"]) if d.get("match_report") else None
        d.pop("created_at", None)
        d.pop("updated_at", None)
        return JobPosting(**d)

    def list_jobs(self, status: str = "", min_score: Optional[float] = None, limit: int = 500) -> List[JobPosting]:
        where, params = [], []
        if status:
            where.append("status = ?")
            params.append(status)
        if min_score is not None:
            where.append("match_score IS NOT NULL AND match_score >= ?")
            params.append(float(min_score))
        sql = "SELECT * FROM jobs"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY (match_score IS NULL), match_score DESC, updated_at DESC LIMIT ?"
        params.append(int(limit))
        with self._connect() as conn:
            return [self._row_to_job(r) for r in conn.execute(sql, params).fetchall()]

    def update_match(self, uid: str, score: float, grade: str, report: Dict[str, Any], status: str = "scored") -> None:
        """更新评分，绝不把已批准/已投递/已跳过的岗位状态回退为 scored（防重复投递）。"""
        with _LOCK, self._connect() as conn:
            conn.execute(
                """UPDATE jobs
                   SET match_score=?, match_grade=?, match_report=?,
                       status=CASE WHEN status IN ('approved', 'sent', 'skipped') THEN status ELSE ? END,
                       updated_at=?
                   WHERE uid=?""",
                (score, grade, json.dumps(report, ensure_ascii=False), status, _now_iso(), uid),
            )

    def update_draft(self, uid: str, message: str, status: str = "drafted") -> None:
        """保存草稿，不回退已投递/已跳过状态。"""
        with _LOCK, self._connect() as conn:
            conn.execute(
                """UPDATE jobs
                   SET draft_message=?,
                       status=CASE WHEN status IN ('sent', 'skipped') THEN status ELSE ? END,
                       updated_at=?
                   WHERE uid=?""",
                (message, status, _now_iso(), uid),
            )

    def update_status(self, uid: str, status: str) -> None:
        with _LOCK, self._connect() as conn:
            conn.execute(
                "UPDATE jobs SET status=?, updated_at=? WHERE uid=?",
                (status, _now_iso(), uid),
            )

    def stats(self) -> Dict[str, Any]:
        with self._connect() as conn:
            total = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
            by_status = {
                r[0]: r[1] for r in conn.execute("SELECT status, COUNT(*) FROM jobs GROUP BY status").fetchall()
            }
            by_source = {
                r[0]: r[1] for r in conn.execute("SELECT source, COUNT(*) FROM jobs GROUP BY source").fetchall()
            }
        return {"total": total, "by_status": by_status, "by_source": by_source}

    def export_csv(self, jobs: List[JobPosting]) -> bytes:
        buf = io.StringIO()
        buf.write("\ufeff")
        w = csv.writer(buf)
        w.writerow(["UID", "等级", "评分", "状态", "公司", "岗位", "薪资", "地点", "来源", "匹配要点", "风险/缺口", "链接"])
        for j in jobs:
            rep = j.match_report or {}
            w.writerow([
                j.uid, j.match_grade, j.match_score if j.match_score is not None else "",
                j.status, j.company, j.title, j.salary, "/".join(j.locations), j.source,
                " | ".join(rep.get("matched_evidence") or []),
                " | ".join(rep.get("gaps") or []),
                j.url,
            ])
        return buf.getvalue().encode("utf-8")

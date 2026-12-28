"""全国城市与招聘平台城市码注册表（支持多城市、全国、远程办公）。

覆盖全国直辖市、省会、计划单列市、新一线及主要二三线城市（含 BOSS 直聘标准城市码）。
未在表内的地级市/县级市仍支持按中文城市名直接匹配官网与职位地点字段。
"""

import re

# (正式市名, 简称/别名, 省份, BOSS城市码)
_RAW_CITIES = [
    ("全国", ["全国", "不限", "all", "china"], "全国", "100010000"),
    ("北京市", ["北京", "beijing", "bj"], "北京", "101010100"),
    ("上海市", ["上海", "shanghai", "sh"], "上海", "101020100"),
    ("广州市", ["广州", "guangzhou", "gz"], "广东", "101280100"),
    ("深圳市", ["深圳", "shenzhen", "sz"], "广东", "101280600"),
    ("成都市", ["成都", "chengdu", "cd"], "四川", "101270100"),
    ("杭州市", ["杭州", "hangzhou", "hz"], "浙江", "101210100"),
    ("重庆市", ["重庆", "chongqing", "cq"], "重庆", "101040100"),
    ("武汉市", ["武汉", "wuhan", "wh"], "湖北", "101200100"),
    ("西安市", ["西安", "xian", "xa"], "陕西", "101110100"),
    ("南京市", ["南京", "nanjing", "nj"], "江苏", "101190100"),
    ("苏州市", ["苏州", "suzhou", "su"], "江苏", "101190400"),
    ("天津市", ["天津", "tianjin", "tj"], "天津", "101030100"),
    ("长沙市", ["长沙", "changsha", "cs"], "湖南", "101250100"),
    ("郑州市", ["郑州", "zhengzhou", "zz"], "河南", "101180100"),
    ("青岛市", ["青岛", "qingdao", "qd"], "山东", "101120200"),
    ("大连市", ["大连", "dalian", "dl"], "辽宁", "101070200"),
    ("厦门市", ["厦门", "xiamen", "xm"], "福建", "101230200"),
    ("福州市", ["福州", "fuzhou", "fz"], "福建", "101230100"),
    ("合肥市", ["合肥", "hefei", "hf"], "安徽", "101220100"),
    ("济南市", ["济南", "jinan", "jn"], "山东", "101120100"),
    ("沈阳市", ["沈阳", "shenyang", "sy"], "辽宁", "101070100"),
    ("长春市", ["长春", "changchun", "cc"], "吉林", "101060100"),
    ("哈尔滨市", ["哈尔滨", "harbin", "hrb"], "黑龙江", "101050100"),
    ("昆明市", ["昆明", "kunming", "km"], "云南", "101290100"),
    ("南宁市", ["南宁", "nanning", "nn"], "广西", "101300100"),
    ("贵阳市", ["贵阳", "guiyang", "gy"], "贵州", "101260100"),
    ("南昌市", ["南昌", "nanchang", "nc"], "江西", "101240100"),
    ("太原市", ["太原", "taiyuan", "ty"], "山西", "101100100"),
    ("石家庄市", ["石家庄", "shijiazhuang", "sjz"], "河北", "101090100"),
    ("无锡市", ["无锡", "wuxi", "wx"], "江苏", "101190200"),
    ("宁波市", ["宁波", "ningbo", "nb"], "浙江", "101210400"),
    ("温州市", ["温州", "wenzhou", "wz"], "浙江", "101210700"),
    ("珠海市", ["珠海", "zhuhai", "zh"], "广东", "101280700"),
    ("佛山市", ["佛山", "foshan", "fs"], "广东", "101280800"),
    ("东莞市", ["东莞", "dongguan", "dg"], "广东", "101281600"),
    ("惠州市", ["惠州", "huizhou", "hui"], "广东", "101280300"),
    ("中山市", ["中山", "zhongshan", "zs"], "广东", "101281700"),
    ("常州市", ["常州", "changzhou", "cz"], "江苏", "101191100"),
    ("南通市", ["南通", "nantong", "nt"], "江苏", "101190500"),
    ("嘉兴市", ["嘉兴", "jiaxing", "jx"], "浙江", "101210300"),
    ("绍兴市", ["绍兴", "shaoxing", "sx"], "浙江", "101210500"),
    ("金华市", ["金华", "jinhua", "jh"], "浙江", "101210900"),
    ("泉州市", ["泉州", "quanzhou", "qz"], "福建", "101230500"),
    ("烟台市", ["烟台", "yantai", "yt"], "山东", "101120500"),
    ("潍坊市", ["潍坊", "weifang", "wf"], "山东", "101120600"),
    ("徐州市", ["徐州", "xuzhou", "xz"], "江苏", "101190800"),
    ("扬州市", ["扬州", "yangzhou", "yz"], "江苏", "101190600"),
    ("海口市", ["海口", "haikou", "hk"], "海南", "101310100"),
    ("三亚市", ["三亚", "sanya"], "海南", "101310200"),
    ("兰州市", ["兰州", "lanzhou", "lz"], "甘肃", "101160100"),
    ("银川市", ["银川", "yinchuan"], "宁夏", "101170100"),
    ("西宁市", ["西宁", "xining", "xn"], "青海", "101150100"),
    ("呼和浩特市", ["呼和浩特", "huhehaote", "hohhot"], "内蒙古", "101080100"),
    ("乌鲁木齐市", ["乌鲁木齐", "urumqi"], "新疆", "101130100"),
    ("拉萨市", ["拉萨", "lhasa"], "西藏", "101140100"),
    ("保定市", ["保定", "baoding", "bd"], "河北", "101090200"),
    ("廊坊市", ["廊坊", "langfang", "lf"], "河北", "101090600"),
    ("唐山市", ["唐山", "tangshan", "ts"], "河北", "101090500"),
    ("洛阳市", ["洛阳", "luoyang", "ly"], "河南", "101180900"),
    ("宜昌市", ["宜昌", "yichang", "yc"], "湖北", "101200900"),
    ("襄阳市", ["襄阳", "xiangyang", "xy"], "湖北", "101200200"),
    ("绵阳市", ["绵阳", "mianyang", "my"], "四川", "101270400"),
    ("芜湖市", ["芜湖", "wuhu"], "安徽", "101220300"),
    ("桂林市", ["桂林", "guilin", "gl"], "广西", "101300500"),
    ("昆山市", ["昆山", "kunshan", "ks"], "江苏", "101190404"),
]

CITIES = []
_INDEX = {}

for _name, _aliases, _prov, _boss_code in _RAW_CITIES:
    short = _name.rstrip("市") if _name != "全国" else "全国"
    entry = {
        "name": _name,
        "short_name": short,
        "aliases": list(_aliases),
        "province": _prov,
        "boss_code": _boss_code,
    }
    CITIES.append(entry)
    for k in (_name, short, *_aliases, _boss_code):
        _INDEX[str(k).strip().lower()] = entry


def list_cities(keyword=""):
    kw = (keyword or "").strip().lower()
    if not kw:
        return [dict(c) for c in CITIES]
    out = []
    for c in CITIES:
        hay = " ".join([c["name"], c["short_name"], c["province"], c["boss_code"], *c["aliases"]]).lower()
        if kw in hay:
            out.append(dict(c))
    return out


def resolve_city(query):
    """解析城市信息，未收录的市/县也会返回规范化结构（boss_code 默认全国码）。"""
    raw = (query or "").strip()
    if not raw:
        return None
    low = raw.lower()
    if low in _INDEX:
        return dict(_INDEX[low])
    stripped = re.sub(r"(?:市|省|自治区|特别行政区)$", "", low)
    if stripped in _INDEX:
        return dict(_INDEX[stripped])
    return {
        "name": raw,
        "short_name": raw.rstrip("市"),
        "aliases": [raw.rstrip("市")],
        "province": "",
        "boss_code": "100010000",
    }


def boss_city_code(city_query):
    """查询 BOSS 直聘城市码（默认全国 100010000）。"""
    info = resolve_city(city_query)
    return info["boss_code"] if info else "100010000"


def matches_target_cities(job_locations, target_cities, allow_remote=True, jd_text=""):
    """判断岗位地点是否命中求职者目标城市列表。

    - target_cities 为空或含「全国」/「不限」→ 全部通过；
    - allow_remote=True 且岗位地点/正文含「远程/Remote/居家办公」→ 通过；
    - 否则按城市简称或省份匹配。
    """
    targets = [str(c).strip() for c in (target_cities or []) if str(c).strip()]
    if not targets or any(t in ("全国", "不限", "all", "*") for t in targets):
        return True

    locs_blob = " ".join(str(x) for x in (job_locations or []))
    if allow_remote and re.search(r"远程|remote|居家办公|wfh", locs_blob + " " + (jd_text or ""), re.I):
        return True

    if not locs_blob.strip():
        return True  # 未标城市不误杀，交给后续阶段核实

    for t in targets:
        info = resolve_city(t)
        short = info["short_name"] if info else t.rstrip("市")
        if short and short in locs_blob:
            return True
    return False

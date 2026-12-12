"""内置服装库的四维标注（颜色/风格/材质/季节）校验。

背景（2026-12-12）：之前只靠正则从文案关键词兜底匹配，导致图格里大量单品（如红黑格子衬衫、
蓝色宽松衬衫、酒红蕾丝吊带、丝袜/配饰等）颜色、材质或季节落成「未标注」。
现在给 98 个内置条目补齐了人工+视觉核对后的默认标注 `builtinCostumeAttributes`，
同时保留服务端 `metadata.json` 对默认值的覆盖能力。
"""
import json
import re
from pathlib import Path

APP_JS = Path(__file__).resolve().parents[1] / "static" / "app.js"

PALETTE_COLORS = {
    "白色", "黑色", "灰色", "粉色", "红色", "黄色", "绿色",
    "蓝色", "紫色", "棕色", "米色", "金色", "银色", "肤色",
}
VALID_SEASONS = {"春季", "夏季", "秋季", "冬季"}
EMPTY_GARMENT_IDS = {"builtin-6", "builtin-28", "builtin-29", "builtin-54", "builtin-66"}


def _js() -> str:
    return APP_JS.read_text(encoding="utf-8")


def _parse_builtin_attributes() -> dict:
    src = _js()
    m = re.search(r"const builtinCostumeAttributes = (\{.*?\});", src, re.S)
    assert m, "app.js 缺少 builtinCostumeAttributes"
    # 把 JS 单引号对象转成合法 JSON 再解析
    body = re.sub(r"'([^']*)'", r'"\1"', m.group(1))
    body = re.sub(r"\b(color|style|material|season):", r'"\1":', body)
    body = re.sub(r",\s*([}\]])", r"\1", body)
    return json.loads(body)


def _builtin_count() -> int:
    src = _js()
    m0 = re.search(r"const smartCostumes = \[(.*?)\];", src, re.S)
    initial = re.findall(r"\['([^']+)',\s*'([^']+)'\]", m0.group(1))
    count = len(initial)
    for m in re.finditer(r"addCostumeExamples\('[^']+',\s*'[^']+',\s*'[^']+',\s*\[(.*?)\]\);", src, re.S):
        count += len(re.findall(r"\[(null|\d+),\s*'[^']+'", m.group(1)))
    m_loop = re.search(r"for \(const \[category, entries\] of \[(.*?)\]\) addCostumeExamples\('style', category, 'styles', entries\);", src, re.S)
    for cat_m in re.finditer(r"\['[^']+',\s*\[(.*?)\]\]\s*,", m_loop.group(1), re.S):
        count += len(re.findall(r"\[(null|\d+),\s*'[^']+'", cat_m.group(1)))
    return count


def test_every_builtin_costume_has_attributes_entry():
    attrs = _parse_builtin_attributes()
    total = _builtin_count()
    expected = {f"builtin-{i}" for i in range(total)}
    assert set(attrs) == expected


def test_all_clothing_items_have_valid_four_dimensions():
    attrs = _parse_builtin_attributes()
    for cid, entry in attrs.items():
        assert set(entry) == {"color", "style", "material", "season"}, cid
        for k, vals in entry.items():
            assert isinstance(vals, list) and len(vals) <= 8, (cid, k)
            assert len(set(vals)) == len(vals), (cid, k, vals)
        assert set(entry["color"]).issubset(PALETTE_COLORS), (cid, entry["color"])
        assert entry["style"], (cid, "风格不能为空")
        assert entry["season"] and set(entry["season"]).issubset(VALID_SEASONS), (cid, entry["season"])
        if cid in EMPTY_GARMENT_IDS:
            assert entry["color"] == [] and entry["material"] == [], cid
        else:
            assert entry["color"], (cid, "实体服装应有颜色")
            assert entry["material"], (cid, "实体服装应有材质")


def test_costume_facet_values_merges_builtin_before_server_override():
    src = _js()
    seg = src[src.index("function costumeFacetValues("):]
    seg = seg[:seg.index("\n}\n")]
    assert "builtinCostumeAttributes[id]" in seg
    b_pos = seg.index("builtinCostumeAttributes[id]")
    o_pos = seg.index("outfit?.attributes")
    m_pos = seg.index("costumeMetadata[id]?.attributes")
    assert b_pos < o_pos < m_pos, "服务端 metadata 必须能覆盖默认标注"

"""「最近生成」只放自己的作品；「他人 · 邮箱」标记只留在生成记录里。

背景（2026-12-10 用户反馈）：管理员的「最近生成 · 视频 / 图片」里混进了别人的图，
每张都挂着「他人 · pmCPtA · admin@minimg.local」这样的标记，一屏全是与本人无关的缩略图。
用户定的边界是：管理员的特权只体现在**生成队列**和**生成记录**能看到别人的东西，
工作台里的「最近生成」应该和普通用户一样，只看自己的。

前端逻辑在 static/app.js，没有单测框架，这里用源码级断言守三件事：
1. loadRecent 在遍历任务时跳过 is_mine === false 的任务；
2. renderRecentItem 不再挂 owner-tag（否则等于把过滤又绕回去了）；
3. historyTile 仍然挂 owner-tag（生成记录里必须看得出是谁的）。
"""
import re
from pathlib import Path

APP_JS = Path(__file__).resolve().parents[1] / "static" / "app.js"


def js() -> str:
    return APP_JS.read_text(encoding="utf-8")


def fn_body(src: str, header: str) -> str:
    """从 `header` 开始，截到下一个顶格 `}` 为止（这些函数都是顶格声明）。"""
    start = src.index(header)
    end = src.index("\n}\n", start)
    return src[start:end]


# ---------- 1) 最近生成只收自己的 ----------

def test_load_recent_skips_other_peoples_jobs():
    body = fn_body(js(), "async function loadRecent(")
    assert "is_mine === false" in body, \
        "loadRecent 必须跳过别人的任务，否则最近生成里会混进他人的图"
    guard = body.index("is_mine === false")
    loop = body.index("for (const job of jobs)")
    assert guard > loop, "过滤要写在遍历任务的循环里"


def test_guard_runs_before_files_are_collected():
    """过滤必须在收集文件之前，不能先塞进去再删。"""
    body = fn_body(js(), "async function loadRecent(")
    guard = body.index("is_mine === false")
    collect = body.index("isCompletedResultItem(item)")
    assert guard < collect


# ---------- 2) 最近生成的缩略图不再带归属标签 ----------

def test_recent_items_have_no_owner_tag():
    body = fn_body(js(), "function renderRecentItem(")
    assert "owner-tag" not in body, "最近生成不该显示「他人 · 邮箱」"
    assert "esc(ctxJob.owner" not in body
    assert "ctxJob" not in body, "不需要再拿任务上下文判归属了"


def test_recent_item_still_renders_every_action():
    """删标签不能顺手把按钮删掉。"""
    body = fn_body(js(), "function renderRecentItem(")
    assert "recent-first-frame" in body
    assert "recent-add-chain" in body
    assert "recent-item" in body


# ---------- 3) 生成记录里必须保留归属标签 ----------

def test_history_tile_keeps_owner_tag():
    body = fn_body(js(), "function historyTile(")
    assert 'class="owner-tag"' in body, "生成记录里管理员必须能看出这张图是谁的"
    assert "is_mine === false" in body


def test_other_owners_delete_still_warns():
    """归属标签之外，删别人的图仍然要弹确认。"""
    body = fn_body(js(), "function historyTile(")
    assert "confirm_other" in body or "这不是你生成的" in body


# ---------- 4) 不要在别处偷偷加回来 ----------

def test_owner_tag_appears_exactly_once():
    """全文件只保留生成记录这一处 owner-tag，新增的地方要先想清楚是不是又漏了。"""
    hits = re.findall(r'class="owner-tag"', js())
    assert len(hits) == 1, "owner-tag 只该出现在 historyTile 里，实际 %d 处" % len(hits)

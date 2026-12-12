from pathlib import Path
import re

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "static"


def test_library_card_menu_no_duplicate_apply_and_clean_icon():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    css = (STATIC / "app.css").read_text(encoding="utf-8")

    # 三点用 CSS 画的细圆点（3px），不再是粗字体“···”
    assert "summary.textContent = '···'" not in js
    assert re.search(r"\.library-card-menu summary::before[^{]*\{[^}]*box-shadow", css)
    assert re.search(r"\.history-tile-menu summary::before", css)
    assert "['应用素材', actions.apply]" not in js
    assert "['查看详情', actions.detail], ['编辑信息', actions.edit], ['删除素材', actions.remove]" in js

    assert "min-width:138px" not in css
    assert re.search(r"\.library-card-menu\s*>\s*div\s*\{[^}]*width:\s*max-content", css)
    assert re.search(r"\.library-card-menu\s+button\s*\{[^}]*white-space:\s*nowrap", css)


def test_all_four_libraries_apply_jump_to_workbench():
    js = (STATIC / "app.js").read_text(encoding="utf-8")

    # 四个库应用后都走 openMaterialRecipe() -> showView('workbench')，并提示去向
    assert "function openMaterialRecipe()" in js
    assert js.count("openMaterialRecipe()") >= 4
    assert "showView('workbench')" in js
    assert "toast('头像已加入自由组合 · 图1')" in js
    assert "toast('姿势已加入自由组合 · 图2')" in js
    assert "toast('服装已加入自由组合 · 图3')" in js
    assert "apply: () => loadPrompt(p, 'compose')," in js


def test_history_tile_menu_closes_on_outside_click_and_escape():
    js = (STATIC / "app.js").read_text(encoding="utf-8")

    assert ".history-tile-menu[open]" in js
    assert "function closeCardMenus(except)" in js
    assert "document.addEventListener('click', event => closeCardMenus(event.target), true)" in js
    assert "event.key === 'Escape'" in js

from pathlib import Path
import re

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "static"


def test_library_card_menu_no_duplicate_apply_and_clean_icon():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    css = (STATIC / "app.css").read_text(encoding="utf-8")

    assert 'id="studio-more"' in html
    assert "#studio-more" in js
    assert "summary.textContent = '···'" not in js
    assert "['应用素材', actions.apply]" not in js
    assert "['查看详情', actions.detail], ['编辑信息', actions.edit], ['删除素材', actions.remove]" in js

    assert "min-width:138px" not in css
    assert re.search(r"\.library-card-menu\s*>\s*div\s*\{[^}]*width:\s*max-content", css)
    assert re.search(r"\.library-card-menu\s+button\s*\{[^}]*white-space:\s*nowrap", css)


def test_all_four_libraries_apply_jump_to_workbench():
    js = (STATIC / "app.js").read_text(encoding="utf-8")

    # Avatars and screen poses switch to workbench + toast when not in materialPicker
    assert "toast('已将「' + p.label + '」加入配方')" in js
    assert "toast('已将「' + label + '」加入配方')" in js
    # VNCCS poses jump to workbench + toast after importing
    assert "toast('已将「' + imported.label + '」加入配方')" in js
    # Costumes apply directly via applyCostumeSelection -> showView('workbench')
    assert "applyCostumeSelection({ index, id: costumeId(index, costume), costume }" in js
    assert "async function applyCostumeSelection(" in js
    # Prompts apply directly via loadPrompt(p) -> applyLoadedPrompt -> showView('workbench')
    assert "apply: () => loadPrompt(p)," in js


def test_history_tile_menu_closes_on_outside_click_and_escape():
    js = (STATIC / "app.js").read_text(encoding="utf-8")

    assert ".history-tile-menu[open]" in js
    assert "function closeCardMenusExcept(target)" in js
    assert "menu.addEventListener('toggle'" in js
    assert "event.key === 'Escape'" in js

import tomllib
import xml.etree.ElementTree as ET

from pptable import setup_wizard as sw
from pptable.config import load_config
from pptable.tasks import task_xml
from pptable.tomlw import dumps


def test_toml_roundtrip_keeps_unc_paths_tokens_and_lists():
    data = {k: dict(v) for k, v in sw.DEFAULTS.items()}
    data["google"]["spreadsheet_id"] = "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789_-abcd"
    data["wb"]["token"] = 'abc"def\\ghi'
    data["notify"]["vk_peers"] = ["https://vk.ru/example_user", 2000000001]
    data["files"]["dest_root"] = r"\\192.168.2.99\макеты на печать\ПЕСОК"
    text = dumps(data, "шапка\nвторая строка")
    back = tomllib.loads(text)
    assert back == data


def test_saved_config_loads(tmp_path):
    p = tmp_path / "config.toml"
    data = sw.load_raw(p)                      # нет файла — значения по умолчанию
    data["google"]["spreadsheet_id"] = "X"
    sw.save_raw(p, data)
    cfg = load_config(p)
    assert cfg.spreadsheet_id == "X" and cfg.dry_run is True and cfg.ozon_auto_ship is True
    assert cfg.files.dest_root == r"\\192.168.2.99\макеты на печать\ПЕСОК"
    assert cfg.credentials_file == str(tmp_path / "service-account.json")
    # повторная загрузка сохраняет изменённое и добавляет недостающее
    p.write_text('[google]\nspreadsheet_id = "Y"\n', encoding="utf-8")
    assert sw.load_raw(p)["google"]["spreadsheet_id"] == "Y" and sw.load_raw(p)["run"]["interval_minutes"] == 10


def test_parse_sheet_id():
    url = "https://docs.google.com/spreadsheets/d/1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789_-abcd/edit?usp=sharing"
    assert sw.parse_sheet_id(url) == "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789_-abcd"
    assert sw.parse_sheet_id(" abc ") == "abc"


def test_task_xml_is_valid():
    xml = task_xml(r"C:\PPTable\PPTable.exe", 'run --config "C:\\PPTable\\config.toml"', r"C:\PPTable", 10,
                   r"PC\user&co")
    root = ET.fromstring(xml.replace('encoding="UTF-16"', ""))
    ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
    assert root.find(".//t:Repetition/t:Interval", ns).text == "PT10M"
    assert root.find(".//t:Exec/t:Arguments", ns).text == 'run --config "C:\\PPTable\\config.toml"'
    assert root.find(".//t:Principal/t:UserId", ns).text == r"PC\user&co"
    assert root.find(".//t:MultipleInstancesPolicy", ns).text == "IgnoreNew"


def test_product_types_from_config(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text("""[google]
spreadsheet_id = "X"
[rules]
material = "Флизелин"
[files]
dest_root = 'D:\печать'
[type_mesh]
enabled = false
[type_painting]
library_roots = 'D:\картины'
layout_margin_cm = 10
""", encoding="utf-8")
    cfg = load_config(p)
    w, m, k = (cfg.type(x) for x in ("wallpaper", "mesh", "painting"))
    # старые [rules]/[files] — это настройки обоев
    assert w.material == "Флизелин" and w.dest_root == r"D:\печать" and w.product_type == "Обои"
    assert m.enabled is False and m.article_regex == "^FF-"
    assert k.library_roots == [r"D:\картины"] and k.layout_margin_cm == 10
    assert cfg.type("") is w     # задания из старых версий без типа


def test_notify_channel_in_config(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text('[google]\nspreadsheet_id = "X"\n', encoding="utf-8")
    assert load_config(p).notify_channel == "vk"          # старые конфиги — как раньше, VK
    p.write_text('[google]\nspreadsheet_id = "X"\n[notify]\nchannel = "Mattermost"\n'
                 'mattermost_webhook = "https://mm/hooks/a"\n', encoding="utf-8")
    cfg = load_config(p)
    assert cfg.notify_channel == "mattermost" and cfg.mattermost_webhook == "https://mm/hooks/a"
    data = sw.load_raw(p)
    assert data["notify"]["channel"] == "Mattermost" and data["notify"]["mattermost_username"] == "PPTable"


def test_sgp_settings(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text('[google]\nspreadsheet_id = "X"\n', encoding="utf-8")
    cfg = load_config(p)
    assert cfg.sgp.enabled and cfg.sgp.base_url == "https://customcraft-mes.ru" and cfg.sgp.wait_minutes == 60
    p.write_text('[google]\nspreadsheet_id = "X"\n[sgp]\nenabled = false\n', encoding="utf-8")
    assert load_config(p).sgp.enabled is False
    assert sw.load_raw(p)["sgp"]["base_url"] == "https://customcraft-mes.ru"

import shutil
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

CONFIG_XML = Path(r"C:\Users\Public\Documents\极域课堂管理系统软件V6.0 2016 豪华版\18\Configuration\Config.xml")

COMMANDS_TO_ADD = [
    (
        "[高清投屏] 1.一键部署到学生机",
        r"C:\Windows\System32\cmd.exe",
        r"/c \\aijj\veydep\hdcast\部署到本机.bat",
    ),
    (
        "[高清投屏] 2.开启60帧投屏",
        r"C:\Windows\System32\cmd.exe",
        r"/c C:\Users\Public\HDCast\开始收看投屏.bat",
    ),
    (
        "[高清投屏] 3.关闭高清投屏",
        r"C:\Windows\System32\cmd.exe",
        r"/c C:\Users\Public\HDCast\关闭收看投屏.bat",
    ),
]


def main():
    if not CONFIG_XML.exists():
        print(f"[错误] 未找到极域配置文件: {CONFIG_XML}")
        return

    backup = CONFIG_XML.with_name(f"Config.xml.bak-{datetime.now().strftime('%Y%m%d-%H%M%S')}")
    shutil.copy2(CONFIG_XML, backup)
    print(f"[已备份] {backup}")

    tree = ET.parse(CONFIG_XML)
    root = tree.getroot()

    target_section = None
    for module in root.findall("./modules/module"):
        if module.attrib.get("name") == "teacher":
            for sec in module.findall("./section"):
                if sec.attrib.get("name") == "RemoteCommand1":
                    target_section = sec
                    break

    if target_section is None:
        print("[错误] 未在 Config.xml 中找到 teacher/RemoteCommand1 节点。")
        return

    keys = {k.attrib["name"]: k for k in target_section.findall("./key")}
    num_key = keys.get("NumCommands")
    num = int(num_key.attrib["value"]) if num_key is not None else 0

    existing_descs = {
        k.attrib.get("value")
        for name, k in keys.items()
        if name.startswith("CommandDesc")
    }

    added = 0
    for desc, cmdline, params in COMMANDS_TO_ADD:
        if desc in existing_descs:
            print(f"[跳过] 已存在命令: {desc}")
            continue

        idx = num
        for kname, ktype, kval in [
            (f"CommandAutoSearch{idx}", "0", "1"),
            (f"CommandDispStyle{idx}", "0", "0"),
            (f"CommandDesc{idx}", "1", desc),
            (f"CommandLine{idx}", "1", cmdline),
            (f"CommandParameters{idx}", "1", params),
        ]:
            el = ET.SubElement(target_section, "key", {"name": kname, "type": ktype, "value": kval})
            el.tail = "\n                "
        num += 1
        added += 1
        print(f"[新增] {desc}")

    if num_key is not None:
        num_key.attrib["value"] = str(num)

    tree.write(CONFIG_XML, encoding="utf-8", xml_declaration=True)
    print(f"\n完成！共新增 {added} 条极域远程命令。请重启极域教师端使其生效。")


if __name__ == "__main__":
    main()

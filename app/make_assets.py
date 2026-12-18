from pathlib import Path
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"


def _draw_icon(bg_top: tuple[int, int, int], bg_bot: tuple[int, int, int], accent: tuple[int, int, int], kind: str) -> Image.Image:
    size = 256
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Rounded square gradient background
    mask = Image.new("L", (size, size), 0)
    mdraw = ImageDraw.Draw(mask)
    mdraw.rounded_rectangle([12, 12, size - 13, size - 13], radius=54, fill=255)

    grad = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    gpx = grad.load()
    for y in range(size):
        t = y / float(size - 1)
        r = int(bg_top[0] * (1 - t) + bg_bot[0] * t)
        g = int(bg_top[1] * (1 - t) + bg_bot[1] * t)
        b = int(bg_top[2] * (1 - t) + bg_bot[2] * t)
        for x in range(size):
            gpx[x, y] = (r, g, b, 255)
    img.paste(grad, (0, 0), mask)

    # Monitor bezel
    draw.rounded_rectangle([44, 54, 212, 174], radius=18, outline=(255, 255, 255, 245), width=12)
    draw.rounded_rectangle([58, 68, 198, 160], radius=8, fill=(15, 23, 42, 215))

    # Monitor stand
    draw.rectangle([114, 174, 142, 198], fill=(255, 255, 255, 240))
    draw.rounded_rectangle([84, 196, 172, 210], radius=7, fill=(255, 255, 255, 240))

    if kind == "teacher":
        # Play / Broadcast triangle + signal arcs
        draw.polygon([(108, 90), (108, 140), (154, 115)], fill=accent)
        draw.arc([146, 82, 186, 148], start=-45, end=45, fill=(255, 255, 255, 230), width=7)
    elif kind == "student":
        # Connected checkmark / live screen dot
        draw.line([(98, 116), (120, 138), (162, 94)], fill=accent, width=14, joint="curve")
    else:
        # Setup download arrow
        draw.rectangle([118, 82, 138, 122], fill=accent)
        draw.polygon([(96, 118), (160, 118), (128, 150)], fill=accent)

    return img


def _write_version_file(path: Path, internal_name: str, orig_filename: str, description: str) -> None:
    content = f"""# UTF-8
VSVersionInfo(
  ffi=FixedFileInfo(
    filevers=(7, 22, 0, 0),
    prodvers=(7, 22, 0, 0),
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo(
      [
      StringTable(
        '080404b0',
        [StringStruct('CompanyName', 'ClassCast Classroom Systems'),
        StringStruct('FileDescription', '{description}'),
        StringStruct('FileVersion', '7.22.0.0'),
        StringStruct('InternalName', '{internal_name}'),
        StringStruct('LegalCopyright', 'Copyright (C) 2026 ClassCast Classroom Systems'),
        StringStruct('OriginalFilename', '{orig_filename}'),
        StringStruct('ProductName', 'ClassCast Pro 高清多媒体电子教室系统'),
        StringStruct('ProductVersion', '7.22.0.0')])
      ]),
    VarFileInfo([VarStruct('Translation', [2052, 1200])])
  ]
)
"""
    path.write_text(content, encoding="utf-8")


def main():
    ASSETS.mkdir(parents=True, exist_ok=True)
    sizes = [(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]

    t_img = _draw_icon((37, 99, 235), (15, 23, 42), (56, 189, 248), "teacher")
    t_img.save(ASSETS / "teacher.ico", format="ICO", sizes=sizes)
    t_img.save(ASSETS / "teacher.png", format="PNG")

    s_img = _draw_icon((5, 150, 105), (15, 23, 42), (74, 222, 128), "student")
    s_img.save(ASSETS / "student.ico", format="ICO", sizes=sizes)
    s_img.save(ASSETS / "student.png", format="PNG")

    i_img = _draw_icon((79, 70, 229), (15, 23, 42), (250, 204, 21), "setup")
    i_img.save(ASSETS / "setup.ico", format="ICO", sizes=sizes)
    i_img.save(ASSETS / "setup.png", format="PNG")

    _write_version_file(
        ASSETS / "version_teacher.txt",
        "ClassCastTeacher",
        "ClassCast教师端.exe",
        "ClassCast Pro 电子教室教师端主程序",
    )
    _write_version_file(
        ASSETS / "version_student.txt",
        "ClassCastStudent",
        "ClassCast学生端.exe",
        "ClassCast Pro 电子教室学生端客户端",
    )
    _write_version_file(
        ASSETS / "version_setup_teacher.txt",
        "ClassCastTeacherSetup",
        "ClassCastPro_教师端安装程序_v7.22.exe",
        "ClassCast Pro 电子教室教师端安装向导",
    )
    _write_version_file(
        ASSETS / "version_setup_student.txt",
        "ClassCastStudentSetup",
        "ClassCastPro_学生端安装程序_v7.22.exe",
        "ClassCast Pro 电子教室学生端安装与静默部署程序",
    )
    print("Generated icons & PE version files in:", ASSETS)


if __name__ == "__main__":
    main()

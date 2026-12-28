#!/usr/bin/env python3
"""应用图标资产打包工具（只处理图标资产，不修改任何窗口或业务代码）。

用法：
  python tools/icon/build_app_icon.py --src path/to/master.png --write
      裁剪透明外接框、居中到正方形画布，输出：
        static/app-icon.png      (512×512 RGBA)
        static/app-icon.ico      (16/24/32/48/64/128/256 多尺寸，供 csproj ApplicationIcon / 窗口 / 托盘 / 开屏浮标共用)
        static/favicon.ico       (16/32/48)
      未加 --write 时只做 dry-run 打印信息，不写任何 static 文件。

  python tools/icon/build_app_icon.py --src path/to/master.png --preview out.png
      额外导出一张包含 16/24/32/48 小尺寸与深浅任务栏模拟的预览图。
"""
from __future__ import annotations

import argparse
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[2]
STATIC = ROOT / "static"
ICO_SIZES = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
FAVICON_SIZES = [(16, 16), (32, 32), (48, 48)]


def normalize_master(src: Path, canvas: int = 1024, fill_ratio: float = 0.86) -> Image.Image:
    im = Image.open(src).convert("RGBA")
    # 清除 alpha<32 的微光/游离噪点（生成模型常带 alpha=8~9 的边缘薄雾，会把外接框撑歪）
    r, g, b, a = im.split()
    a = a.point(lambda v: 0 if v < 32 else v)
    im = Image.merge("RGBA", (r, g, b, a))
    # alpha > 32 外接框，避免微弱噪点扩大外框
    mask = a.point(lambda v: 255 if v > 32 else 0)
    bbox = mask.getbbox()
    if bbox is None:
        raise ValueError(f"图片完全透明，无法作为图标: {src}")
    im = im.crop(bbox)
    w, h = im.size
    scale = (canvas * fill_ratio) / max(w, h)
    nw, nh = max(1, round(w * scale)), max(1, round(h * scale))
    im = im.resize((nw, nh), Image.Resampling.LANCZOS)
    out = Image.new("RGBA", (canvas, canvas), (0, 0, 0, 0))
    out.paste(im, ((canvas - nw) // 2, (canvas - nh) // 2), im)
    return out


def save_ico_multi(master: Image.Image, path: Path, sizes: list[tuple[int, int]]) -> None:
    # Pillow 的 ICO 保存用 base 256 图像并附加指定 sizes，即可内嵌全套多分辨率帧
    base = master.resize((256, 256), Image.Resampling.LANCZOS)
    base.save(path, format="ICO", sizes=sizes)


def render_preview(master: Image.Image, out_path: Path, title: str = "图标预览") -> None:
    font_path = r"C:\Windows\Fonts\msyh.ttc"
    f_title = ImageFont.truetype(font_path, 30)
    f_sub = ImageFont.truetype(font_path, 20)
    W, H = 900, 460
    board = Image.new("RGB", (W, H), "#F5F7FB")
    d = ImageDraw.Draw(board)
    d.text((36, 24), title, fill="#1F2937", font=f_title)
    big = master.resize((200, 200), Image.Resampling.LANCZOS)
    board.paste(big, (36, 90), big)
    # 小尺寸序列
    x = 280
    for s in (48, 32, 24, 16):
        sm = master.resize((s, s), Image.Resampling.LANCZOS)
        board.paste(sm, (x, 150), sm)
        d.text((x - 2, 210), f"{s}px", fill="#6B7280", font=f_sub)
        x += 90
    # 浅任务栏
    d.rounded_rectangle((280, 270, 860, 334), radius=14, fill="#F3F4F6", outline="#D8DCE3")
    bar32 = master.resize((32, 32), Image.Resampling.LANCZOS)
    board.paste(bar32, (550, 286), bar32)
    tray16 = master.resize((16, 16), Image.Resampling.LANCZOS)
    board.paste(tray16, (810, 295), tray16)
    d.text((292, 289), "浅色任务栏 / 托盘", fill="#4B5563", font=f_sub)
    # 深任务栏
    d.rounded_rectangle((280, 348, 860, 412), radius=14, fill="#202020", outline="#3A3A3A")
    board.paste(bar32, (550, 364), bar32)
    board.paste(tray16, (810, 373), tray16)
    d.text((292, 367), "深色任务栏 / 托盘", fill="#D1D5DB", font=f_sub)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    board.save(out_path)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--src", required=True, help="1024 级透明底主图 PNG 路径")
    ap.add_argument("--write", action="store_true", help="实际写入 static/ 下的图标资产（默认只预览/检查）")
    ap.add_argument("--preview", help="可选：输出浅/深任务栏模拟预览图路径")
    args = ap.parse_args()

    master = normalize_master(Path(args.src))
    print(f"已规范化主图: {args.src} -> 1024x1024, fill_ratio=0.86, alpha>=32")

    if args.preview:
        render_preview(master, Path(args.preview), title=Path(args.src).stem)
        print(f"预览图已写出: {args.preview}")

    if not args.write:
        print("dry-run：未修改 static/。确认选定后加 --write 写入图标资产。")
        return

    master.resize((512, 512), Image.Resampling.LANCZOS).save(STATIC / "app-icon.png")
    save_ico_multi(master, STATIC / "app-icon.ico", ICO_SIZES)
    save_ico_multi(master, STATIC / "favicon.ico", FAVICON_SIZES)
    print("已更新 static/app-icon.png、static/app-icon.ico、static/favicon.ico（重编 desktop 后 exe/窗口/托盘/开屏同步生效）")


if __name__ == "__main__":
    main()

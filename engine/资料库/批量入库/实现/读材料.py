"""读材料:把一个文件读成文字或页图(pdf文字层/无则渲染前3页、图片缩图、docx转文字),不认的扩展名跳过。"""
import io
import os
import re
import shutil
import subprocess
import tempfile
import zipfile

TEXT_MIN = 50          # pdf 文字层少于此字数视为扫描件
MAX_CHARS = 20000
MAX_PAGES = 3
MAX_SIDE = 1600
IMG_EXT = {".jpg", ".jpeg", ".png", ".webp", ".heic"}


def _跳(原因):
    return {"ok": False, "类型": "跳过", "文字": "", "图": [], "原因": 原因}


def _缩(im):
    im = im.convert("RGB")
    im.thumbnail((MAX_SIDE, MAX_SIDE))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def _图文件(path, ext):
    from PIL import Image
    if ext == ".heic":
        try:
            import pillow_heif
            pillow_heif.register_heif_opener()
        except ImportError:
            tmp = tempfile.mkdtemp(prefix="heic_")
            try:
                out = os.path.join(tmp, "o.png")
                tool = shutil.which("heif-convert") or shutil.which("convert") or shutil.which("magick")
                if not tool:
                    return _跳("heic 无解码器")
                cmd = [tool, path, out] if "heif" in tool else [tool, path + "[0]", out]
                subprocess.run(cmd, capture_output=True, timeout=60)
                if not os.path.exists(out):
                    return _跳("heic 转换失败")
                path = out
                return {"ok": True, "类型": "图", "文字": "", "图": [{"page": 1, "png": _缩(Image.open(path))}], "原因": ""}
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
    im = Image.open(path)
    im.seek(0)
    return {"ok": True, "类型": "图", "文字": "", "图": [{"page": 1, "png": _缩(im)}], "原因": ""}


def _pdf(path):
    try:
        r = subprocess.run(["pdftotext", "-layout", "-l", "30", path, "-"], capture_output=True, timeout=60)
    except Exception as e:
        return _跳("pdf 读取失败:%s" % type(e).__name__)
    if r.returncode != 0:
        return _跳("pdf 损坏或加密")
    text = r.stdout.decode("utf-8", "ignore").strip()
    if len(re.sub(r"\s", "", text)) >= TEXT_MIN:
        return {"ok": True, "类型": "文字", "文字": text[:MAX_CHARS], "图": [], "原因": ""}
    tmp = tempfile.mkdtemp(prefix="pdfpg_")
    try:
        subprocess.run(["pdftoppm", "-png", "-r", "110", "-l", str(MAX_PAGES), path, os.path.join(tmp, "p")],
                       capture_output=True, timeout=120)
        from PIL import Image
        图 = []
        for i, f in enumerate(sorted(os.listdir(tmp)), 1):
            图.append({"page": i, "png": _缩(Image.open(os.path.join(tmp, f)))})
        if not 图:
            return _跳("pdf 无文字层且渲染失败")
        return {"ok": True, "类型": "图", "文字": text[:MAX_CHARS], "图": 图, "原因": "pdf文字层过短,渲染前%d页(短文字仍带回供敏感扫描)" % len(图)}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _docx(path):
    try:
        with zipfile.ZipFile(path) as z:
            if sum(i.file_size for i in z.infolist()) > 200 << 20:
                return _跳("docx 解压后过大")
            xml = z.read("word/document.xml").decode("utf-8", "ignore")
    except Exception:
        return _跳("docx 损坏")
    xml = xml.replace("</w:p>", "\n").replace("<w:tab/>", "\t")
    text = re.sub(r"<[^>]+>", "", xml)
    for a, b in (("&lt;", "<"), ("&gt;", ">"), ("&quot;", '"'), ("&apos;", "'"), ("&amp;", "&")):
        text = text.replace(a, b)
    text = text.strip()
    if not text:
        return _跳("docx 无文字")
    return {"ok": True, "类型": "文字", "文字": text[:MAX_CHARS], "图": [], "原因": ""}


def 读(路径):
    ext = os.path.splitext(路径)[1].lower()
    if not os.path.isfile(路径) or os.path.islink(路径):
        return _跳("不是普通文件")
    try:
        if ext == ".pdf":
            return _pdf(路径)
        if ext == ".docx":
            return _docx(路径)
        if ext in IMG_EXT:
            return _图文件(路径, ext)
    except Exception as e:
        return _跳("读取失败:%s" % type(e).__name__)
    return _跳("不认的扩展名%s" % (ext or "(无)"))

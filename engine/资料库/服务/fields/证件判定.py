"""文件公开/私有判定:含身份证等个人私密信息者私有,判不了按私有。"""
import os
import re
import shutil
import subprocess
import tempfile
import zipfile

OCR_MAX_PAGES = 10
MIN_PAGE_CHARS = 20      # PDF 页文字少于此且有图,走 OCR
MIN_OCR_CHARS = 8        # OCR 得字少于此视为没读出来
SHORT_PAGE_CHARS = 1500  # 证件词只在短页生效:证件页字少,论文和名单提到这些词不算
RETRY_DPI = 400          # 扫描件号码没读全时的复读分辨率
FULL_PAGE_INCHES = (6, 8)  # 嵌入图不小于此视为整页扫描
_NAME_RE = re.compile(r'身份证(?!明)|护照|户口|社保卡|银行卡|驾驶证|通行证|id[-_ ]?card|passport', re.I)
_ID_STRICT = re.compile(r'(?<!\d)\d{17}[\dXx](?!\d)')
_ID_RELAXED = re.compile(r'(?<!\d)\d(?:[ \t\-]?\d){16}[ \t\-]?[\dXx](?!\d)')
_KEYWORDS = ('公民身份号码', '居民身份证', 'P<CHN')
_COMBO = ('签发机关', '有效期限')   # 身份证背面常把标题认错,靠这对词兜
# 证件词表唯一来源(存量试算也调 严格命中,不另抄)。来自 严格词;国籍、手机、护照号形、持证人、
# 户主(会中「用户主界面」)、单独的民族/住址、社保/医保 在普通证明上误伤或风险高,不收。加词前跑对照组与抽样。
# 手机号不是词,另由 _PHONE 全文判。
严格词 = tuple((n, re.compile(p, re.I)) for n, p in (
    ('护照', r'护照|passport|P<+[A-Z]{3}|通行证|往来港澳'),
    ('身份', r'身份证(?![明书])|身份号|公民身份'),
    ('户籍', r'户口|户籍|常住人口'),
    ('卡证', r'工作证(?![明书])|校园卡|教职工卡|学生证(?![明书])|社保卡|社会保障卡|医保卡|银行卡|'
             r'驾驶证|驾驶执照|结婚证|居住证(?!明)'),
))
_SHORT_COMBO = ('民族', '住址')   # 身份证正面号码没读出时靠这对词兜
_PHONE = re.compile(r'(?<!\d)1[3-9]\d{9}(?!\d)')
_NEAR_ID = re.compile(r'(?<!\d)\d{15,19}(?!\d)')
_IMG_EXT = {'.png', '.jpg', '.jpeg', '.bmp', '.tif', '.tiff', '.webp', '.gif'}
_TXT_EXT = {'.txt', '.md', '.csv', '.json', '.tsv', '.xml', '.html', '.htm', '.bib', '.tex'}
_ZIP_EXT = {'.docx', '.xlsx', '.pptx'}


class _Undetermined(Exception):
    pass


def _res(权限, 依据, 说明=''):
    return {'权限': 权限, '依据': 依据, '说明': 说明}


def _id_ok(s):
    s = s.upper()
    if len(s) != 18 or not s[:17].isdigit():
        return False
    w = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
    code = '10X98765432'[sum(int(c) * k for c, k in zip(s[:17], w)) % 11]
    if code != s[17]:
        return False
    y, m, d = int(s[6:10]), int(s[10:12]), int(s[12:14])
    return 1800 <= y <= 2200 and 1 <= m <= 12 and 1 <= d <= 31


def _hit(text, relaxed=False):
    """命中返回依据名,否则 None。不返回命中内容。"""
    squeezed = re.sub(r'\s+', '', text)   # OCR 中文字间常带空格
    for k in _KEYWORDS:
        if k in squeezed:
            return '证件关键词'
    if all(k in squeezed for k in _COMBO):
        return '证件背面组合词'
    for m in _ID_STRICT.finditer(text):
        if _id_ok(m.group()):
            return '身份证号(校验位正确)'
    if relaxed:
        for m in _ID_RELAXED.finditer(text):
            if re.sub(r'[ \t\-]', '', m.group())[:17].isdigit():
                return '身份证号形态(OCR放宽)'
    if _PHONE.search(text) or (relaxed and _PHONE.search(squeezed)):
        return '手机号'   # 去空白只用于 OCR(会拆开数字);文本层去空白会把公式乱码粘成假号码
    return None


def 严格命中(文本, OCR=False):
    """返回命中的词类名列表(证件词 + 手机);不返回命中内容。"""
    squeezed = re.sub(r'\s+', '', 文本)
    phone = _PHONE.search(文本) or (OCR and _PHONE.search(squeezed))
    return [n for n, p in 严格词 if p.search(squeezed)] + (['手机'] if phone else [])


def _card_hit(text):
    """短页上的证件词;长页不看。"""
    if len(re.sub(r'\s+', '', text)) > SHORT_PAGE_CHARS:
        return None
    squeezed = re.sub(r'\s+', '', text)
    for n, p in 严格词:
        if p.search(squeezed):
            return '证件词:' + n
    if all(k in squeezed for k in _SHORT_COMBO):
        return '证件正面组合词'
    return None


def _run(cmd, timeout=120):
    # tesseract 默认多线程,机器忙时单页实测超 700 秒,超时会把普通证书判私有;单线程约 20 秒
    env = dict(os.environ, OMP_THREAD_LIMIT='1')
    return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout, env=env)


def _ocr_available():
    return shutil.which('tesseract') is not None


def _ocr(img_path):
    """OCR 一张图,返回文本;不可用/失败抛 _Undetermined。"""
    if not _ocr_available():
        raise _Undetermined('OCR 不可用')
    for lang in ('chi_sim+eng', 'eng'):
        r = _run(['tesseract', img_path, 'stdout', '-l', lang])
        if r.returncode == 0:
            txt = r.stdout.decode('utf-8', 'replace')
            if len(re.sub(r'\s', '', txt)) < MIN_OCR_CHARS:
                raise _Undetermined('OCR 得字过少')
            return txt
    raise _Undetermined('OCR 失败')


def _has_valid_id(text):
    return any(_id_ok(m.group()) for m in _ID_STRICT.finditer(text))


def _render_ocr(path, page, dpi, td):
    base = os.path.join(td, 'p%d_%d' % (page, dpi))
    r = _run(['pdftoppm', '-r', str(dpi), '-f', str(page), '-l', str(page), '-png', '-singlefile', path, base])
    if r.returncode != 0 or not os.path.exists(base + '.png'):
        raise _Undetermined('PDF 页转图失败')
    return _ocr(base + '.png')


def _ocr_page(path, page, td):
    """OCR 一页;出现号码长度的数字串却没过校验,高分辨率复读一次,只认校验位正确的。"""
    text = _render_ocr(path, page, 200, td)
    if _has_valid_id(text) or not _NEAR_ID.search(re.sub(r'\s+', '', text)):
        return text
    try:
        again = _render_ocr(path, page, RETRY_DPI, td)
    except _Undetermined:
        return text
    return again if _has_valid_id(again) else text


def _image_pages(listing):
    """解析 pdfimages -list,返回 (有图的页, 有整页扫描图的页)。"""
    pages, scans = set(), set()
    for line in listing.splitlines()[2:]:
        p = line.split()
        if not (p and p[0].isdigit()):
            continue
        pages.add(int(p[0]))
        try:
            w, h = int(p[3]) / float(p[12]), int(p[4]) / float(p[13])
        except (IndexError, ValueError, ZeroDivisionError):
            continue
        if min(w, h) >= FULL_PAGE_INCHES[0] and max(w, h) >= FULL_PAGE_INCHES[1]:
            scans.add(int(p[0]))
    return pages, scans


def _pdf(path):
    """返回 (正文列表, OCR文本列表)。无字有图的页必 OCR;带文本层的整页扫描短页也 OCR(文本层可能认错)。"""
    if not shutil.which('pdftotext'):
        raise _Undetermined('缺 pdftotext')
    r = _run(['pdftotext', '-layout', path, '-'])
    if r.returncode != 0:
        raise _Undetermined('PDF 加密或损坏')
    pages = r.stdout.decode('utf-8', 'replace').split('\f')
    if pages and not pages[-1].strip():
        pages.pop()
    sizes = {i + 1: len(re.sub(r'\s', '', t)) for i, t in enumerate(pages)}
    need = {p for p, n in sizes.items() if n < MIN_PAGE_CHARS}
    short = {p for p, n in sizes.items() if MIN_PAGE_CHARS <= n <= SHORT_PAGE_CHARS}
    if not shutil.which('pdfimages'):
        if need:
            raise _Undetermined('缺 pdfimages')
        return pages, []
    li = _run(['pdfimages', '-list', path])
    if li.returncode != 0:
        if need:
            raise _Undetermined('PDF 图片信息读取失败')
        return pages, []
    imgpages, scans = _image_pages(li.stdout.decode('utf-8', 'replace'))
    ocr_pages = sorted(need & imgpages)
    if len(ocr_pages) > OCR_MAX_PAGES:
        raise _Undetermined('图片页超限')
    # 夹层页有文本兜底:超额不算判不了,读不出也不算
    extra = sorted(short & scans)[:OCR_MAX_PAGES - len(ocr_pages)]
    if not ocr_pages and not extra:
        return pages, []
    if not _ocr_available() or not shutil.which('pdftoppm'):
        raise _Undetermined('OCR 不可用')
    out, layered = [], []
    with tempfile.TemporaryDirectory() as td:
        for p in ocr_pages:
            out.append(_ocr_page(path, p, td))
        for p in extra:
            try:
                layered.append(_ocr_page(path, p, td))
            except _Undetermined:
                continue
    # 夹层页 OCR 并入正文,不走放宽号码:毕业证编号也是 18 位,只认校验位正确的
    return pages + layered, out


def _zip(path):
    texts, imgs = [], []
    try:
        z = zipfile.ZipFile(path)
    except Exception:
        raise _Undetermined('文件损坏')
    with z:
        names = z.namelist()
        total = 0
        for n in names:
            low = n.lower()
            if low.endswith('.xml') or low.endswith('.rels') or low.endswith('.txt'):
                with z.open(n) as f:
                    b = f.read(30_000_000)
                total += len(b)
                if total > 200_000_000:
                    raise _Undetermined('文件过大')
                t = b.decode('utf-8', 'replace')
                texts.append(re.sub(r'<[^>]+>', ' ', t))
            elif '/media/' in low and os.path.splitext(low)[1] in _IMG_EXT:
                imgs.append(n)
        if not texts:
            raise _Undetermined('未知格式')
        if len(imgs) > OCR_MAX_PAGES:
            raise _Undetermined('图片页超限')
        ocr = []
        if imgs:
            if not _ocr_available():
                raise _Undetermined('OCR 不可用')
            with tempfile.TemporaryDirectory() as td:
                for i, n in enumerate(imgs):
                    p = os.path.join(td, 'm%d%s' % (i, os.path.splitext(n)[1]))
                    with open(p, 'wb') as f:
                        f.write(z.read(n))
                    try:
                        ocr.append(_ocr(p))
                    except _Undetermined as e:
                        if '得字过少' in str(e):
                            continue    # 装饰小图,无字
                        raise
    return texts, ocr


def _text(path):
    b = open(path, 'rb').read(50_000_000)
    for enc in ('utf-8', 'gb18030'):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            pass
    raise _Undetermined('文本无法解码')


def _kind(path, ext):
    with open(path, 'rb') as f:
        head = f.read(16)
    if head.startswith(b'%PDF'):
        return 'pdf'
    if head.startswith(b'PK'):
        return 'zip'
    if head.startswith((b'\x89PNG', b'\xff\xd8\xff', b'GIF8', b'BM', b'II*\x00', b'MM\x00*')) or \
            (head[:4] == b'RIFF' and head[8:12] == b'WEBP'):
        return 'img'
    if ext in _IMG_EXT:
        return 'img'
    if ext in _TXT_EXT:
        return 'txt'
    return None


def _verdict(texts, ocr):
    """文本与 OCR 结果 → 依据名或 None。号码和关键词全文看,证件词逐页看。"""
    return _hit('\n'.join(texts)) or next((h for h in (_hit(t, True) for t in ocr) if h), None) \
        or next((h for h in (_card_hit(t) for t in list(texts) + list(ocr)) if h), None)


def _inspect(path, ext):
    """返回依据名(命中)或 None(全读到且无命中);判不了抛 _Undetermined。"""
    k = _kind(path, ext)
    if k == 'pdf':
        pages, ocr = _pdf(path)
        return _verdict(pages, ocr)
    if k == 'zip':
        if ext not in _ZIP_EXT:
            raise _Undetermined('未知格式')
        texts, ocr = _zip(path)
        return _verdict(texts, ocr)
    if k == 'img':
        return _verdict([], [_ocr(path)])
    if k == 'txt':
        return _verdict([_text(path)], [])
    raise _Undetermined('未知格式')


def 判定(路径, 文件名=None, 模型判断=None):
    """返回 {权限:'public'|'private', 依据, 说明};永不抛异常,异常判 private。"""
    try:
        if 模型判断 == '是':
            return _res('private', '模型判断', '模型判为个人私密')
        name = 文件名 or os.path.basename(str(路径))
        if _NAME_RE.search(name or ''):
            return _res('private', '文件名含证件词', '按文件名判为个人私密')
        ext = os.path.splitext(name or '')[1].lower()
        if not ext:
            ext = os.path.splitext(str(路径))[1].lower()
        try:
            h = _inspect(str(路径), ext)
        except _Undetermined as e:
            if 模型判断 == '否':
                return _res('public', '模型判断', '内容判不了(%s),采信模型判断:否' % e)
            return _res('private', '判不了', '内容判不了:%s;按私有' % e)
        if h:
            return _res('private', h, '文本命中个人私密特征')
        return _res('public', '无命中', '全部文本已读,未见个人私密特征')
    except Exception as e:  # noqa: BLE001
        return _res('private', '异常', '判定异常(%s);按私有' % type(e).__name__)

"""个人信息.json 的静态加密:整份 Fernet(AES-128-CBC+HMAC),密钥在库目录之外。
为什么:库目录会被备份/同步/拷贝,明文号码一拷就泄;密钥单放 ~/.config/ziliaoku 的 0600 文件,拷库不带密钥(使用者自选)。
读兼容旧明文(迁移用);写一律密文。密文文件以 b"ENC1:" 开头。"""
import json, os, sys
from pathlib import Path
sys.dont_write_bytecode = True
from cryptography.fernet import Fernet, InvalidToken

头 = b"ENC1:"


def 密钥文件():
    e = os.environ.get("PERSONAL_INFO_KEY_FILE")
    if e:
        return Path(e)
    return Path.home() / ".config/ziliaoku/个人信息.key"   # 固定位置:终端与上游的 ZLK_STATE 不同,不能跟它走


def _钥(建=False):
    p = 密钥文件()
    if p.exists():
        return Fernet(p.read_bytes().strip())
    if not 建:
        raise RuntimeError("个人信息密钥文件不存在,无法解密")
    p.parent.mkdir(parents=True, exist_ok=True)
    k = Fernet.generate_key()
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(k)
    return Fernet(k)


def 是密文(b):
    return bytes(b).startswith(头)


def 加(文本):
    return 头 + _钥(True).encrypt(文本.encode("utf-8"))


def 解(b):
    """密文→文本;旧明文原样当文本返回。"""
    if not 是密文(b):
        return bytes(b).decode("utf-8")
    try:
        return _钥().decrypt(bytes(b)[len(头):]).decode("utf-8")
    except InvalidToken:
        raise RuntimeError("个人信息解密失败(密钥不对或文件损坏)")


def 读json(p):
    return json.loads(解(Path(p).read_bytes()))


def 写字节(p, 数据, 模式=0o600):
    p = Path(p); tmp = p.with_suffix(p.suffix + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 模式)
    with os.fdopen(fd, "wb") as f:
        f.write(数据)
    os.replace(tmp, p)


def 迁移(库目录):
    """库目录里的 个人信息.json 与 备份/个人信息-*.json 若是明文就就地加密;返回加密件数。"""
    库目录 = Path(库目录); n = 0
    for p in [库目录 / "个人信息.json"] + sorted((库目录 / "备份").glob("个人信息-*.json")):
        if p.is_file() and not 是密文(p.read_bytes()):
            写字节(p, 加(p.read_text(encoding="utf-8"))); n += 1
    return n

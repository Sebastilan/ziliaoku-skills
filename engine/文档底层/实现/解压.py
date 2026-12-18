"""安全解压:lsar 先列后解,限额、拒路径穿越与符号链接、加密包要密码不猜、GBK 名转码,绝不执行解出的文件。"""
import json
import os
import re
import shutil
import subprocess

ARCH_EXT = ('.zip', '.rar', '.7z', '.tar', '.gz', '.tgz', '.bz2', '.xz')


def _列(包, 密码, 编码=None):
    cmd = ['lsar', '-j']
    if 编码:
        cmd += ['-e', 编码]
    if 密码:
        cmd += ['-p', 密码]
    r = subprocess.run(cmd + [包], capture_output=True, text=True, timeout=120)
    try:
        return json.loads(r.stdout)
    except Exception:
        return None


def _乱码(名):
    return '\ufffd' in 名 or bool(re.search('(%[0-9a-f]{2}){2,}', 名)) or bool(re.search('[\u0080-\u00ff]{2,}', 名))


def _有汉字(名):
    return bool(re.search('[\u4e00-\u9fff]', 名))


def _坏名(名):
    n = 名.replace('\\', '/')
    if n.startswith('/') or re.match(r'^[A-Za-z]:', n) or '\x00' in n:
        return '绝对路径'
    if '..' in n.split('/'):
        return '路径穿越'
    return None


def _检(条目们, 总字节, 文件数):
    """返回 (拒, 总大小, 文件数, 加密)"""
    拒, 总, 数, 加密 = [], 0, 0, False
    for e in 条目们:
        名 = e.get('XADFileName', '')
        if e.get('XADIsDirectory'):
            continue
        why = _坏名(名)
        if e.get('XADIsLink'):
            why = '符号链接'
        if why:
            拒.append({'名': 名, '原因': why})
            continue
        数 += 1
        总 += int(e.get('XADFileSize') or 0)
        加密 = 加密 or bool(e.get('XADIsEncrypted'))
    return 拒, 总, 数, 加密


def _清(目标, 拒):
    """解后复核:删符号链接与逃出目标的项,统一权限(去可执行位)。"""
    根 = os.path.realpath(目标)
    for d, ds, fs in os.walk(目标, followlinks=False):
        for n in ds + fs:
            p = os.path.join(d, n)
            if os.path.islink(p):
                os.unlink(p)
                拒.append({'名': os.path.relpath(p, 目标), '原因': '符号链接'})
            elif not os.path.realpath(p).startswith(根 + os.sep):
                shutil.rmtree(p, ignore_errors=True) if os.path.isdir(p) else os.unlink(p)
                拒.append({'名': n, '原因': '逃出目标'})
            else:
                os.chmod(p, 0o755 if os.path.isdir(p) else 0o644)


def _解一层(包, 目标, 密码, 总字节, 文件数, 拒):
    info = _列(包, 密码)
    if not info or not info.get('lsarContents'):
        return {'错误': '无法识别或无法读取压缩包'}
    编码 = None
    名们 = [e.get('XADFileName', '') for e in info['lsarContents']]
    低信 = float(info.get('lsarConfidence') or 0) < 0.9
    if any(_乱码(n) or (低信 and not n.isascii()) for n in 名们):
        alt = _列(包, 密码, 'GB18030')
        if alt and alt.get('lsarContents') and any(
                _有汉字(e.get('XADFileName', '')) for e in alt['lsarContents']):
            info, 编码 = alt, 'GB18030'
    条目们 = info['lsarContents']
    新拒, 总, 数, 加密 = _检(条目们, 总字节, 文件数)
    拒.extend(新拒)
    if 数 > 文件数:
        return {'错误': f'文件数 {数} 超过上限 {文件数}'}
    if 总 > 总字节:
        return {'错误': f'解压后 {总} 字节超过上限 {总字节}'}
    if 加密 and not 密码:
        return {'需密码': True, '错误': '压缩包加密,需要密码'}
    坏 = {e['XADIndex'] for e in 条目们
          if e.get('XADIsLink') or _坏名(e.get('XADFileName', ''))}
    好 = [str(e['XADIndex']) for e in 条目们 if e['XADIndex'] not in 坏 and not e.get('XADIsDirectory')]
    if not 好:
        return {'错误': '没有可解的文件'}
    os.makedirs(目标, exist_ok=True)
    cmd = ['unar', '-q', '-D', '-nr', '-f', '-k', 'skip', '-o', 目标]
    if 编码:
        cmd += ['-e', 编码]
    if 密码:
        cmd += ['-p', 密码]
    r = subprocess.run(cmd + ['-i', 包] + 好, capture_output=True, text=True, timeout=1800)
    if r.returncode != 0:
        if 加密:
            return {'需密码': True, '错误': '密码不对或无法解密'}
        return {'错误': '解压失败'}
    return {}


def _内嵌包(目标):
    out = []
    for d, _, fs in os.walk(目标):
        for n in fs:
            if n.lower().endswith(ARCH_EXT):
                out.append(os.path.join(d, n))
    return out


def 解压(包路径, 目标目录, 密码=None, 总字节=1 << 30, 文件数=2000, 嵌套=3):
    """解压包到目标目录(须为新建/空目录);返回 {ok, 文件, 拒, 需密码, 错误}。"""
    拒 = []
    结果 = {'ok': False, '文件': [], '拒': 拒, '需密码': False, '错误': ''}
    if not os.path.isfile(包路径):
        结果['错误'] = '压缩包不存在'
        return 结果
    if os.path.isdir(目标目录) and os.listdir(目标目录):
        结果['错误'] = '目标目录非空'
        return 结果
    err = _解一层(包路径, 目标目录, 密码, 总字节, 文件数, 拒)
    if err:
        结果.update({'需密码': bool(err.get('需密码')), '错误': err.get('错误', '')})
        return 结果
    for 层 in range(嵌套):
        内 = _内嵌包(目标目录)
        if not 内:
            break
        for p in 内:
            子 = p + '.解包'
            e = _解一层(p, 子, 密码, 总字节, 文件数, 拒)
            if e:
                拒.append({'名': os.path.relpath(p, 目标目录), '原因': '内嵌包未解:' + e.get('错误', '')})
            else:
                os.unlink(p)
    else:
        if _内嵌包(目标目录):
            拒.append({'名': '(嵌套)', '原因': f'嵌套超过 {嵌套} 层,余下不解'})
    _清(目标目录, 拒)
    总, 数 = 0, 0
    文件 = []
    for d, _, fs in os.walk(目标目录):
        for n in sorted(fs):
            a = os.path.join(d, n)
            sz = os.path.getsize(a)
            总 += sz
            数 += 1
            文件.append({'相对': os.path.relpath(a, 目标目录), '绝对': a, '大小': sz})
    if 数 > 文件数 or 总 > 总字节:
        shutil.rmtree(目标目录, ignore_errors=True)
        结果['错误'] = '嵌套解出后超过总量上限,已清除'
        return 结果
    结果.update({'ok': True, '文件': 文件})
    return 结果

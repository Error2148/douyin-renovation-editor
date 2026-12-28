"""Fetch the optional Mandarin GPT-SoVITS assets. Never import or run downloaded code."""

from argparse import ArgumentParser
from hashlib import file_digest, sha256
from http.client import HTTPException
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, build_opener
from zipfile import BadZipFile, ZipFile

HOME = Path(__file__).resolve().parents[1] / 'mambo'
ENGINE = HOME / 'engine'
MODEL = HOME / 'model'
_CACHE = HOME / 'downloads'
_PRETRAINED = ENGINE / 'GPT_SoVITS/pretrained_models'
_G2PW = ENGINE / 'GPT_SoVITS/text/G2PWModel'

_COMMIT = 'd7c2210da8c013e81a94bfc7b811a477c99fd506'
_HF = 'https://huggingface.co/lj1995/GPT-SoVITS/resolve/8f8857563c040d542de108a2c18b0425abd6c9c5/'
_ENGINE_ZIP = ('engine.zip', f'https://codeload.github.com/RVC-Boss/GPT-SoVITS/zip/{_COMMIT}',
               (6682177, '2351004d1eb6d992ffd781c3f6174107f1a7dfd75459d42d88f95022837c9657'))
_VOICE_ZIP = ('mambo.zip', 'https://github.com/Tsukimisaka/MamboTTS/releases/download/v1.2.1/MamboTTS-v1.2.1-full.zip',
              (223155406, '8c4e67356a34a347628deeb99680db16ab5daf8f3321cf6e4cd97ebbcdd8bbe3'))
_G2PW_ZIP = ('G2PWModel_1.1.zip', 'https://www.modelscope.cn/models/kamiorinn/g2pw/resolve/'
             '827f4a519b083e3f37c790c938300241e75692d5/G2PWModel_1.1.zip',
             (588857174, 'b116f6930a7ee55eef6576a8d8e14bf40c1106583439e8ae924b901512379c64'))
_VOICE = {
    'refer.wav': (497006, '8e9c9363e3abc02486012b3c889dc73540aebf044019de4426266c19099658c3'),
}
_PURE_VOICE = {
    **_VOICE,
    'manbo-e10.ckpt': (155309216, '426ac73fe84a8597f60254fe915830f0c3e2412ee41df9d09899911b08911df4'),
    'manbo_e8_s168.pth': (84998275, '80668f169f2c12912adcbbaf5476591b1bff2e35a7f72bc05822baaec1b88073'),
}
_SHARED_CHINESE = {
    'chinese-hubert-base/pytorch_model.bin': (188811417, '24164f129c66499d1346e2aa55f183250c223161ec2770c0da3d3b08cf432d3c'),
    'chinese-hubert-base/config.json': (1449, 'c3e5060a1277e0f078cc6be9da4528a605dba6ece93018981fe2c820e5c7b103'),
    'chinese-roberta-wwm-ext-large/config.json': (963, '3d57de2fd7e80d0e5c8ff194f0bbb6baa10df7e43fc262a0cc71298a78b0a3e5'),
    'chinese-roberta-wwm-ext-large/tokenizer.json': (268962, '173796956820ea27bd14f76bf28162607ff4254807e2948253eb5b46f5bb643b'),
}
_CHINESE = {
    'gsv-v2final-pretrained/s2G2333k.pth': (106035259, '924fdccaa3c574bf139c25c9759aa1ed3b3f99e19a7c529ee996c2bc17663695'),
    **_SHARED_CHINESE,
}
_PURE_CHINESE = {
    **_SHARED_CHINESE,
    'chinese-hubert-base/preprocessor_config.json': (212, 'dcd684124d06722947939d41ea6ae58dbf10968c60a11a29f23ddc602c64a29b'),
    'chinese-roberta-wwm-ext-large/pytorch_model.bin': (651225145, 'e53a693acc59ace251d143d068096ae0d7b79e4b1b503fa84c9dcf576448c1d8'),
}
_PRONUNCIATION = {
    'g2pW.onnx': (635212732, '2eb3c71fd95117b2e1abef8d2d0cd78aae894bbe7f0fac105ddc9c32ce63cbd0'),
    'config.py': (347, 'b6154e494355d14a8d2c8a38d07720f77b34479e26aab21a5f63495ae904da76'),
    'char_bopomofo_dict.json': (1851143, '4832fb6a553a9c5ee0c18b5cb698ce0acc312f324ee77ee61c340266d228184d'),
    'POLYPHONIC_CHARS.txt': (102444, 'cc7e5a3eb377e3289af5e3a6be7505ac11a0d21422f80cfbf161059798f8671b'),
    'MONOPHONIC_CHARS.txt': (120744, 'fe7ed53098648441a94f414ed5fd3395789d1dceb98dc1e584489c2d43036b69'),
    'bopomofo_to_pinyin_wo_tune_dict.json': (7739, '0fe90e26be7653023772b3ad2d08952961bbf295fb39ba685c7172d3d9769f52'),
    'record.log': (81808, 'd56fd692e4fd0090b3e11741f10238ea69bf4b380c0d65894646941e1231aed4'),
    'version': (5, 'cf063c2ce8ac1403d4dca358f0568dfd32684e7a4412e24bc6e7cd1a7cd0cefb'),
}
_PACKAGES = (_ENGINE_ZIP[2][1], _VOICE_ZIP[2][1], _G2PW_ZIP[2][1])
REVISION = (*_PACKAGES, *(digest for _, digest in _CHINESE.values()))
PURE_REVISION = (*_PACKAGES, *(digest for _, digest in _PURE_CHINESE.values()))


def _models(pure):
    return (_PURE_VOICE, _PURE_CHINESE) if pure else (_VOICE, _CHINESE)


def _local(path):
    if not path.is_relative_to(HOME) or path.resolve() != path:
        raise ValueError(f'拒绝访问链接或越界路径：{path}')


def _matches(path, spec):
    _local(path)
    if not path.is_file() or path.stat().st_size != spec[0]:
        return False
    with path.open('rb') as fp:
        return file_digest(fp, 'sha256').hexdigest() == spec[1]


def verify(pure=False):
    """Offline preflight before loading weights; raise on missing or altered assets."""
    voice, chinese = _models(pure)
    for root, files in ((MODEL, voice), (_PRETRAINED, chinese), (_G2PW, _PRONUNCIATION)):
        for name, spec in files.items():
            if not _matches(root / name, spec):
                raise ValueError(f'曼波文件缺失或 SHA-256 校验不符：{root / name}')


class _HTTPSRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        url = urlsplit(newurl)
        domains = ('githubusercontent.com', 'huggingface.co', 'hf.co', 'modelscope.cn')
        if url.scheme != 'https' or not any(url.hostname == d or (url.hostname or '').endswith('.' + d) for d in domains):
            raise ValueError('拒绝未经授权的下载重定向')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _copy(source, path, spec):
    size, expected = spec
    digest = sha256()
    with path.open('wb') as out:
        while chunk := source.read(1024 * 1024):
            if out.tell() + len(chunk) > size:
                raise ValueError(f'文件超出预计大小：{path.name}')
            digest.update(chunk)
            out.write(chunk)
        if out.tell() != size or digest.hexdigest() != expected:
            raise ValueError(f'文件不完整或 SHA-256 校验不符：{path.name}')


def _fetch(tmp, name, url, spec):
    path = _CACHE / name
    if not _matches(path, spec):
        print(f'下载曼波依赖：{name}', flush=True)
        part = tmp / name
        with build_opener(_HTTPSRedirect).open(url, timeout=90) as response:
            _copy(response, part, spec)
        part.replace(path)
    return path


def _prepare(tmp, pure=False):
    # Only the pinned upstream packages and their root config/license, no launchers or installers.
    with ZipFile(_fetch(tmp, *_ENGINE_ZIP)) as archive:
        for item in archive.infolist():
            name = item.filename.removeprefix(f'GPT-SoVITS-{_COMMIT}/')
            if item.is_dir() or not (name.startswith(('GPT_SoVITS/', 'tools/')) or name in ('config.py', 'LICENSE')):
                continue
            target = ENGINE / name
            data = archive.read(item)
            if not _matches(target, (len(data), sha256(data).hexdigest())):
                staged = tmp / 'engine' / name
                staged.parent.mkdir(parents=True, exist_ok=True)
                staged.write_bytes(data)
                yield staged, target

    voice, chinese = _models(pure)
    for root, files, package, prefix in (
        (MODEL, voice, _VOICE_ZIP, 'MamboTTS-v1.2.1-full/models/'),
        (_G2PW, _PRONUNCIATION, _G2PW_ZIP, 'G2PWModel_1.1/'),
    ):
        missing = [name for name, spec in files.items() if not _matches(root / name, spec)]
        if missing:
            with ZipFile(_fetch(tmp, *package)) as archive:
                staged = tmp / root.name
                staged.mkdir()
                for name in missing:
                    with archive.open(prefix + name) as source:
                        _copy(source, staged / name, files[name])
                    yield staged / name, root / name

    for name, spec in chinese.items():
        if not _matches(_PRETRAINED / name, spec):
            yield _fetch(tmp, name.replace('/', '-'), _HF + name, spec), _PRETRAINED / name


def main(pure=False):
    _local(_CACHE)
    _CACHE.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=_CACHE) as tmp:
        # Finish all transfers and checks before publishing any runtime file.
        pending = list(_prepare(Path(tmp), pure))
        for source, target in pending:
            target.parent.mkdir(parents=True, exist_ok=True)
            source.replace(target)
    print(f'曼波引擎及中文模型已就绪：{HOME}')


if __name__ == '__main__':
    parser = ArgumentParser()
    parser.add_argument('--pure', action='store_true', help='准备 GPT-SoVITS v2 纯曼波直读模型')
    args = parser.parse_args()
    try:
        main(pure=args.pure)
    except (OSError, HTTPException, BadZipFile, ValueError) as exc:
        sys.exit(f'曼波资源准备失败：{exc}')

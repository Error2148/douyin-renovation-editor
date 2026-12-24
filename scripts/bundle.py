"""Build a private, portable copy from the release manifest and account videos only."""

from itertools import count
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

import av

from intake import distinct_videos
from media import ROOT, VIDEO, media_files, video_id, work_id
from scan import describe

_TOP = 'douyin-renovation-editor'


def release_files():
    manifest = ROOT / 'bundle-files.txt'
    if manifest.resolve() != manifest or not manifest.is_file():
        raise ValueError('缺少本机打包清单 bundle-files.txt，请解压 Windows 完整包后再打包')
    files = {}
    for name in manifest.read_text(encoding='utf-8-sig').splitlines():
        key = name.casefold()
        if ('\\' in name or ':' in name or key in files or
                any(not part or part.endswith(('.', ' ')) or part in ('.git', '小情工作区')
                    for part in key.split('/'))):
            raise ValueError(f'打包清单含重复或不安全的路径：{name}')
        path = ROOT / name
        if path.resolve() != path or not path.is_file():
            raise ValueError(f'完整包文件缺失或指向其他位置：{name}')
        files[key] = path
    required = {'bundle-files.txt', 'runtime/python.exe', 'SKILL.md', 'studio.cmd', 'install.cmd',
                'scripts/doctor.py', 'scripts/install.py', 'scripts/studio.py'}
    if not {name.casefold() for name in required} <= files.keys():
        raise ValueError('清单缺少启动文件或运行环境，请重新解压 Windows 完整包')
    return files.values()


def _versions(path):
    yield path
    for n in count(2):
        yield path.with_stem(f'{path.stem} ({n})')


def _videos(folder):
    candidates = (p for p in media_files(folder, VIDEO) if p.resolve().is_relative_to(folder))
    used = set()
    videos = []
    for path in distinct_videos(candidates):
        try:
            describe(path)
        except (ValueError, OSError, av.FFmpegError) as exc:
            raise ValueError(f'旧作无法读取，请修复或移出后再打包：{path.name}（{exc}）') from exc
        # Flatten private subdirectories, keeping only the work ID and filename topic.
        number = video_id(path)
        stem = path.stem[:96]
        if number and work_id(stem) != number:
            stem = f'{number}-{stem}'
        name = next(p.name for p in _versions(Path(stem + path.suffix)) if p.name.casefold() not in used)
        used.add(name.casefold())
        videos.append((path, name))
    if not videos:
        raise ValueError('账号旧作中没有可打包的视频，请先导入本人有权使用的旧作')
    return videos


def pack(folder: Path) -> Path:
    out = ROOT / '小情工作区' / '转发包'
    if folder != out.parent / '账号旧作' or folder.resolve() != folder or out.resolve() != out:
        raise ValueError('只允许使用本机小情工作区下的账号旧作和转发包目录，不接受目录链接')
    files = release_files()
    videos = _videos(folder)
    out.mkdir(parents=True, exist_ok=True)
    target = out / f'小情剪辑包-含{len(videos)}条旧作.zip'
    print(f'正在打包工具、运行环境和 {len(videos)} 条去重后的旧作…', flush=True)
    with TemporaryDirectory(dir=out) as stage:
        temp = Path(stage) / target.name
        with ZipFile(temp, 'x', ZIP_DEFLATED, compresslevel=6, strict_timestamps=False) as archive:
            for path in files:
                archive.write(path, f'{_TOP}/{path.relative_to(ROOT).as_posix()}')
            for path, name in videos:
                archive.write(path, f'{_TOP}/小情工作区/账号旧作/{name}', compress_type=ZIP_STORED)
        for dest in _versions(target):
            if dest.exists(follow_symlinks=False):
                continue
            try:
                temp.rename(dest)  # Windows refuses to replace a concurrent pack's output.
                break
            except FileExistsError:
                continue
    print(f'已生成：{dest}（{dest.stat().st_size / 1024**2:.1f} MiB）\n含本人旧作，仅限私下转交，请勿公开上传。')
    return dest

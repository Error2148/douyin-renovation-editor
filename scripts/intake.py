"""Import previously exported videos into the local account library."""

from collections import defaultdict
from collections.abc import Iterable
from hashlib import file_digest
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

import av

from media import VIDEO, media_files, video_id, work_id
from scan import describe


def _ordered(paths):
    # Keep the numbered copy when the same export also has a generic name.
    entries = ((path, video_id(path)) for path in paths)
    return sorted(entries, key=lambda item: (item[1] is None, str(item[0])))


def _digest(path):
    with path.open('rb') as src:
        return file_digest(src, 'sha256').digest()


def _copy_video(path, folder, number):
    try:
        describe(path)
    except av.FFmpegError as exc:
        raise ValueError('无法读取视频，请检查文件是否完整') from exc
    # Stage on the destination volume so an interrupted copy is never indexed.
    with TemporaryDirectory(dir=folder, prefix='.导入-') as tmp:
        staged = Path(tmp) / 'video.part'
        copyfile(path, staged)
        name = f'{number}-{path.name}' if number and not work_id(path.name) else path.name
        target = folder / name
        part = 1
        while target.exists(follow_symlinks=False):
            part += 1
            target = folder / f'{Path(name).stem}-{part:02}{path.suffix}'
        return staged.rename(target)


class _Index:
    def __init__(self):
        self.works = set()
        self.files = set()
        self.pending = defaultdict(list)
        self.digests = defaultdict(set)

    def add(self, path, number, folder=None, *, existing=False):
        if not existing and number in self.works:
            return False
        info = path.stat()
        key = info.st_dev, info.st_ino
        size = info.st_size
        duplicate = key in self.files
        digest = None
        # Even equal-sized library files need no reads until a candidate matches their size.
        if not existing and not duplicate and (size in self.pending or size in self.digests):
            digest = _digest(path)
            known = self.digests[size]
            pending = self.pending[size]
            while digest not in known and pending:
                known.add(_digest(pending[-1]))
                pending.pop()
            duplicate = digest in known
        if not duplicate:
            if folder is not None:
                path = _copy_video(path, folder, number)
            if digest is None:
                self.pending[size].append(path)
            else:
                self.digests[size].add(digest)
        self.files.add(key)
        if number:
            self.works.add(number)
        return not duplicate


def distinct_videos(paths: Iterable[Path]):
    index = _Index()
    for path, number in _ordered(paths):
        if index.add(path, number):
            yield path


def _failure(path, exc):
    reason = exc.strerror if isinstance(exc, OSError) else str(exc)
    return f'{path.name}：{reason or "文件读写失败"}'


def _candidates(sources, folder, failures):
    for source in sources:
        try:
            source = source.resolve(strict=True)
            if folder.parent.is_relative_to(source):
                raise ValueError('请指定单独的旧作目录，不要导入整个工具包或工作区')
            if source.is_dir():
                found = False
                for path in media_files(source, VIDEO):
                    if not path.resolve().is_relative_to(source):
                        failures.append(f'{path.name}：链接指向所选目录之外，未导入')
                        continue
                    found = True
                    yield path
                if not found:
                    raise ValueError('文件夹内没有可导入的视频')
            elif source.suffix.lower() in VIDEO and source.is_file():
                yield source
            else:
                raise ValueError('请选择视频文件或文件夹')
        except (ValueError, OSError) as exc:
            failures.append(_failure(source, exc))


def import_videos(sources: Iterable[Path], folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    index = _Index()
    for path in media_files(folder, VIDEO):
        index.add(path, video_id(path), existing=True)
    added = skipped = 0
    failures = []
    for path, number in _ordered(_candidates(sources, folder, failures)):
        try:
            if index.add(path, number, folder):
                added += 1
            else:
                skipped += 1
        except (ValueError, OSError) as exc:
            failures.append(_failure(path, exc))
    if not (added or skipped or failures):
        raise ValueError('请提供要导入的视频文件或文件夹')
    print(f'账号旧作：新增 {added} 条，跳过重复 {skipped} 条，失败 {len(failures)} 项。')
    if failures:
        raise ValueError('\n'.join(failures))

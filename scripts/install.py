"""Install one local editor and register it with the calling Agent, without admin rights."""

from contextlib import ExitStack
import filecmp
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from media import ROOT, VIDEO, media_files, prepare_workspace

_NAME = 'douyin-renovation-editor'
_MARK = '<!-- douyin-renovation-editor: local installation -->'


def _skills(agent):
    home = Path.home()
    if not agent:
        if os.getenv('CLAUDECODE'):
            agent = 'claude'
        elif os.getenv('CODEX_THREAD_ID'):
            agent = 'codex'
        elif os.getenv('PI_TOOL_BRIDGE_SESSION') or os.getenv('PI_CODING_AGENT_DIR'):
            agent = 'omp'
        else:
            agent = 'agents'
    if agent.lower() == 'omp':
        return Path(os.getenv('PI_CODING_AGENT_DIR') or home / '.omp' / 'agent') / 'skills'
    if agent.lower() == 'claude':
        return Path(os.getenv('CLAUDE_CONFIG_DIR') or home / '.claude') / 'skills'
    if agent.lower() in ('agents', 'codex'):
        return home / '.agents' / 'skills'
    directory = Path(agent)
    if not directory.is_absolute():
        raise ValueError('请传 omp、codex、claude、agents 或当前客户端的用户级技能目录绝对路径')
    return directory


def _entry(root):
    # Only the discovery entry belongs in the Agent's skills directory, never client videos.
    meta, end, _ = (ROOT / 'SKILL.md').read_text(encoding='utf-8-sig').partition('\n---\n')
    if not end or f'name: {_NAME}' not in meta.splitlines():
        raise ValueError('技能入口不完整，请使用正式版完整包')
    return (f'{meta}{end}\n{_MARK}\n# 星钻修缮小情 · 本机剪辑\n\n'
            f'工具已经安装。先读取 `{root / "SKILL.md"}`，按其中的工作流程交付视频和封面。\n'
            f'工作目录是 `{root}`，命令从这里执行（PowerShell 用 `.\\studio.cmd`）。'
            '直接使用用户给的片子，不要求重新安装、寻找 ZIP 或登录抖音。\n')


def _install_files(files, root, backup, undo):
    # Update only files on the release allowlist. Never replace or move the workspace.
    for src in files:
        rel = src.relative_to(ROOT)
        dest = root / rel
        if dest.resolve() != dest:
            raise ValueError(f'安装路径含目录或文件链接：{dest}')
        if dest.exists():
            if not dest.is_file():
                raise ValueError(f'程序文件位置已被占用：{dest}')
            if src == dest or filecmp.cmp(src, dest, shallow=False):
                continue
            saved = backup / rel
            saved.parent.mkdir(parents=True, exist_ok=True)
            dest.rename(saved)
            undo.callback(saved.replace, dest)
        else:
            dest.parent.mkdir(parents=True, exist_ok=True)
            undo.callback(dest.unlink, missing_ok=True)
        shutil.copyfile(src, dest)


def install(agent):
    from bundle import release_files
    from intake import import_videos

    root = Path(os.environ['LOCALAPPDATA']).resolve() / _NAME
    if root.resolve() != root:
        raise ValueError(f'安装目录指向其他位置，未覆盖：{root}')
    entry = _skills(agent).resolve() / _NAME / 'SKILL.md'
    if entry.resolve() != entry or (entry.exists() and _MARK not in entry.read_text(encoding='utf-8-sig')):
        raise ValueError(f'已有同名技能或目录链接，未覆盖：{entry}')
    text = _entry(root)
    files = release_files()
    if root.exists() and not (root / 'bundle-files.txt').is_file():
        if any((root / src.relative_to(ROOT)).exists() for src in files):
            raise ValueError(f'安装目录内已有同名文件，未覆盖：{root}')
    root.mkdir(parents=True, exist_ok=True)
    workspace = root / '小情工作区'
    if workspace.resolve() != workspace or (workspace / '账号旧作').resolve() != workspace / '账号旧作':
        raise ValueError('工作区或账号旧作指向其他目录，未修改')
    print('正在安装到当前 Windows 用户，保留已有素材和项目…', flush=True)
    with TemporaryDirectory(dir=root, prefix='.安装-') as tmp, ExitStack() as undo:
        _install_files(files, root, Path(tmp), undo)
        prepare_workspace(workspace)
        check = subprocess.run([root / 'runtime/python.exe', '-B', '-X', 'utf8', root / 'scripts/doctor.py'], cwd=root)
        if check.returncode:
            raise ValueError('完整包自检未通过，未启用新版本')
        source = ROOT / '小情工作区' / '账号旧作'
        if ROOT != root and source.is_dir():
            if source.resolve() != source:
                raise ValueError('随包旧作目录不能是链接')
            if next(media_files(source, VIDEO), None):
                import_videos([source], workspace / '账号旧作')
        entry.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=entry.parent) as temp:
            pending = Path(temp) / 'entry.tmp'
            pending.write_text(text, encoding='utf-8')
            pending.replace(entry)
        undo.pop_all()
    count = sum(1 for _ in media_files(workspace / '账号旧作', VIDEO))
    print(f'基础安装完成｜星钻修缮小情\n技能入口：{entry}\n工作区：{workspace}\n本机旧作：{count} 条')
    print('请在当前 Agent 确认已发现 douyin-renovation-editor。未刷新时新开会话或重启客户端。')
    print(f'基础安装不含新片配音准备。默认纯曼波由一键安装自动准备，也可运行「{root / "启用纯曼波.cmd"}」。')


if __name__ == '__main__':
    try:
        if len(sys.argv) > 2:
            raise ValueError('用法：install.cmd [客户端名称或带引号的技能目录]')
        install(sys.argv[1] if len(sys.argv) == 2 else '')
    except (ImportError, OSError, ValueError, RuntimeError) as exc:
        sys.exit(f'安装失败：{exc}')

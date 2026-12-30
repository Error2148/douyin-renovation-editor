"""Run the optional CUDA voice in its own environment, never in the editor's Python."""

from hashlib import file_digest, sha1, sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from typing import NamedTuple


_HOME = Path(__file__).resolve().parents[1] / 'qwen'
_PYTHON = _HOME / 'runtime/Scripts/python.exe'
_MODEL = _HOME / 'model'
_REPO = 'Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice'
_REVISION = '0c0e3051f131929182e2c023b9537f8b1c68adfe'
# Pinned revision's LFS SHA-256 for both weights, Git blob IDs for the tokenizer and configs.
_FILES = {
    'config.json': (4908, '95d74b20b7485f5dfa09d05988d6c606ec226811'),
    'generation_config.json': (245, '1872b16d4535564abf2db5d6debe6cddd82b7f2e'),
    'merges.txt': (1671839, '20024bfe7c83998e9aeaf98a0cd6a2ce6306c2f0'),
    'preprocessor_config.json': (127, '0525dd953bb9241912f7147666f0d535165d5d4f'),
    'speech_tokenizer/config.json': (2336, '06cc8dc4c5ec8a1929086b71b98c313020d9268b'),
    'speech_tokenizer/configuration.json': (76, 'ab58e2eaf53cd14a1a2a7527d9261ceea93a24cd'),
    'speech_tokenizer/preprocessor_config.json': (234, 'ba40914f4f49ab98a8ca545d4892ef7291a39592'),
    'tokenizer_config.json': (7344, '6ff9fd60cc623bb54bbd603cbd418c97a11528d7'),
    'vocab.json': (2776833, '4783fe10ac3adce15ac8f358ef5462739852c569'),
    'model.safetensors': (3833402552, '38b1d5971bdbd982b561cccec982669a53b0537c3cf5e9bd4778ed07bb2f5137'),
    'speech_tokenizer/model.safetensors': (682293092, '836b7b357f5ea43e889936a3709af68dfe3751881acefe4ecf0dbd30ba571258'),
}
_SEED = 42
# Pitch analysis windows, not target registers. Do not transpose the recording.
_PITCH = {'Vivian': (95, 460), 'Ryan': (65, 330)}
_MIN_SLOPE = 0.55  # Preserve pitch direction and Mandarin lexical tones.


class Delivery(NamedTuple):
    instruction: str
    temperature: float
    subtalker_temperature: float


_PLAIN = Delivery('用普通话，像边走边给身边的人介绍现场。平实清楚，语速稍快，连贯地说，句尾自然收住。', 0.9, 0.9)
_STORY = Delivery('用清亮的女声，像和身边的人说话。普通话，语速稍快，语气平常，句尾轻轻收住。', 0.82, 0.76)
_LOW = Delivery('普通话低音男声。用稍快的日常语速跟熟人讲一件事，平实自然，一气说完。', 0.65, 0.60)


class Prompt(NamedTuple):
    text: str
    speaker: str = 'Vivian'
    story: bool = False


def _delivery(prompt):
    # JSON transports a Prompt as a list. Plain text uses the default preset.
    text, speaker, story = Prompt(prompt) if isinstance(prompt, str) else prompt
    style = _LOW if speaker == 'Ryan' else _STORY if story else _PLAIN
    return text, speaker, style, 8.5 if story else 5.5, _PITCH[speaker]


def cache_key(text):
    # Speed is applied to the dry take, so a new pace keeps the same performance.
    spec = (_REPO, _REVISION, _SEED, _MIN_SLOPE, _delivery(text))
    return sha256(repr(spec).encode()).hexdigest()


def synthesize(texts):
    """One GPU load per edit, even when there are several independent speech runs."""
    if not _PYTHON.is_file() or any(not (_MODEL / name).is_file() for name in _FILES):
        raise ValueError('尚未安装本地千问配音，请运行「启用千问.cmd」。未切换音色。')
    with TemporaryDirectory(dir=_HOME) as folder:
        task = subprocess.run([_PYTHON, '-B', '-X', 'utf8', __file__, folder],
                              input=json.dumps(texts), encoding='utf-8',
                              env=dict(os.environ, HF_HUB_OFFLINE='1', HF_HUB_DISABLE_TELEMETRY='1'))
        if task.returncode:
            raise ValueError('本地千问配音未成功，请检查以上错误和可用显存，或重跑「启用千问.cmd」。未切换音色。')
        for i in range(len(texts)):
            yield Path(folder) / f'{i}.wav'


def _runtime():
    import torch
    if not torch.cuda.is_available() or not torch.cuda.is_bf16_supported():
        sys.exit('本地千问需要可用且支持 BF16 的 NVIDIA CUDA 显卡，请检查显卡、驱动和千问独立环境。')
    import soundfile as sf
    from qwen_tts import Qwen3TTSModel
    return torch, sf, Qwen3TTSModel


def _matches(path, size, expected):
    if path.resolve() != path:
        sys.exit(f'千问模型路径指向其他位置：{path}')
    if not path.is_file() or path.stat().st_size != size:
        return False
    with path.open('rb') as source:
        if path.suffix == '.safetensors':
            digest = file_digest(source, 'sha256')
        else:
            digest = file_digest(source, lambda: sha1(f'blob {size}\0'.encode()))
    return digest.hexdigest() == expected


def _download():
    _runtime()
    import parselmouth
    from huggingface_hub import hf_hub_download

    for name, spec in _FILES.items():
        path = _MODEL / name
        if _matches(path, *spec):
            continue
        print(f'千问文件缺失或校验不符，正在下载：{name}', flush=True)
        hf_hub_download(_REPO, name, revision=_REVISION, local_dir=_MODEL, token=False,
                        force_download=path.exists())
        if not _matches(path, *spec):
            sys.exit(f'千问文件校验失败：{name}')


def _plain_delivery(samples, rate, max_span, pitch_range, speaker):
    """Rein in an unusually animated synthetic take, not its timing or register."""
    import numpy as np
    import parselmouth
    from parselmouth.praat import call

    sound = parselmouth.Sound(samples, rate)
    pitch = sound.to_pitch(time_step=0.01, pitch_floor=pitch_range[0], pitch_ceiling=pitch_range[1])
    hz = pitch.selected_array['frequency']
    voiced = hz[hz > 0]
    if not voiced.size:
        return samples
    low, center, high = np.percentile(voiced, (10, 50, 90))
    span = 12 * np.log2(high / low)
    print(f'{speaker} 原声 · 中位 {center:.0f} Hz，起伏 {span:.1f} 半音', flush=True)
    # A short interjection can legitimately be high. Check the register of a full take.
    if speaker == 'Ryan' and voiced.size >= 100 and center >= 180:
        sys.exit('低声旁白实际落在高声区，未采用或降调。请检查读稿中的角色切换和引语。')
    if span <= max_span:
        return samples

    # Apply one slope in log Hz to the whole take. Never flatten individual words.
    slope = max(_MIN_SLOPE, max_span / span)
    manipulation = call([sound, pitch], 'To Manipulation')
    tier = call(manipulation, 'Extract pitch tier')
    call(tier, 'Formula', f'{center} * (self / {center}) ^ {slope}')
    call([tier, manipulation], 'Replace pitch tier')
    return call(manipulation, 'Get resynthesis (overlap-add)').values[0]


def _generate(folder):
    torch, sf, Qwen3TTSModel = _runtime()
    model = Qwen3TTSModel.from_pretrained(str(_MODEL), device_map='cuda:0', dtype=torch.bfloat16,
                                          attn_implementation='sdpa', local_files_only=True)
    for i, prompt in enumerate(json.load(sys.stdin)):
        text, speaker, style, span, pitch_range = _delivery(prompt)
        torch.manual_seed(_SEED)
        waves, rate = model.generate_custom_voice(
            text=text, speaker=speaker, language='Chinese', instruct=style.instruction,
            temperature=style.temperature, subtalker_temperature=style.subtalker_temperature,
        )
        samples = _plain_delivery(waves[0], rate, span, pitch_range, speaker)
        sf.write(Path(folder) / f'{i}.wav', samples, rate, subtype='FLOAT')


if __name__ == '__main__':
    if sys.argv[1] == '--download':
        _download()
    else:
        _generate(sys.argv[1])

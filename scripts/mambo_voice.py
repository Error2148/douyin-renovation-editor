"""Local MamboTTS: direct GPT-SoVITS speech or a separately selected Mandarin guide."""

from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

from mambo_assets import ENGINE, HOME, MODEL, PURE_REVISION, REVISION, verify


_PYTHON = HOME / 'runtime/Scripts/python.exe'
_GSV = ENGINE / 'GPT_SoVITS'
_PRETRAINED = _GSV / 'pretrained_models'
_SEED = 1234
_NOISE = 0.35
_MAMBO_WEIGHT = 4
_DIRECT = dict(
    prompt_text='大家好，欢迎来到我的频道，今天给大家分享一个有趣的内容',
    prompt_lang='all_zh', text_lang='all_zh', seed=_SEED,
    text_split_method='cut2', parallel_infer=False, split_bucket=False, batch_size=1,
)
# A price, a request and the reveal each need their own sentence. Keep the
# running commentary over a single action together on walk-throughs.
_STORY_DIRECT = dict(_DIRECT, text_split_method='cut3', fragment_interval=0.15)


def pure_cache_key(text, story):
    settings = _STORY_DIRECT if story else _DIRECT
    return sha256(repr((PURE_REVISION, settings, text)).encode()).hexdigest()


def cache_key(guide):
    spec = (REVISION, _SEED, _NOISE, _MAMBO_WEIGHT, guide)
    return sha256(repr(spec).encode()).hexdigest()


def check(texts, *, pure=False):
    if any(re.search('[a-zA-Z]', text) for text in texts):
        raise ValueError('曼波使用中文发音，请在 narration.readings 里把字母改成整句中文读法')
    name = '纯曼波' if pure else '曼波'
    weight = MODEL / 'manbo-e10.ckpt' if pure else _PRETRAINED / 'gsv-v2final-pretrained/s2G2333k.pth'
    if not _PYTHON.is_file() or not weight.is_file() or not (_GSV / 'text/G2PWModel/g2pW.onnx').is_file():
        raise ValueError(f'未装好本地{name}，请运行「启用{name}.cmd」。未切换音色。')


def synthesize_pure(texts, story):
    check(texts, pure=True)
    return _worker('pure', (story, texts), len(texts))


def synthesize(inputs, rate):
    return _worker('guided', (rate, inputs), len(inputs))


def _worker(mode, request, count):
    with TemporaryDirectory(dir=HOME) as folder:
        task = subprocess.run(
            [_PYTHON, '-B', '-X', 'utf8', __file__, mode, folder], cwd=ENGINE,
            input=json.dumps(request), encoding='utf-8',
            env=dict(os.environ, HF_HUB_OFFLINE='1', HF_HUB_DISABLE_TELEMETRY='1',
                     GRADIO_ANALYTICS_ENABLED='False', TORCH_FORCE_WEIGHTS_ONLY_LOAD='1',
                     language='zh_CN', version='v2',
                     bert_path=str(_PRETRAINED / 'chinese-roberta-wwm-ext-large')),
        )
        if task.returncode:
            name = '纯曼波' if mode == 'pure' else '曼波'
            raise ValueError(f'本地{name}合成失败，请检查以上错误或重跑「启用{name}.cmd」。未切换音色。')
        for i in range(count):
            yield Path(folder) / f'{i}.wav'


def _direct(folder):
    import soundfile as sf
    import torch
    from TTS_infer_pack.TTS import TTS, TTS_Config
    from utils import HParams

    torch.set_num_threads(4)
    device = 'cuda' if torch.cuda.is_available() else 'cpu'
    print(f'纯曼波直读 · GPT-SoVITS v2 · {device}', flush=True)
    config = TTS_Config({'version': 'v2', 'custom': {
        'version': 'v2', 'device': device, 'is_half': False,
        't2s_weights_path': str(MODEL / 'manbo-e10.ckpt'),
        'vits_weights_path': str(MODEL / 'manbo_e8_s168.pth'),
        'bert_base_path': str(_PRETRAINED / 'chinese-roberta-wwm-ext-large'),
        'cnhuhbert_base_path': str(_PRETRAINED / 'chinese-hubert-base'),
    }})
    # This pinned MamboTTS checkpoint stores its configuration as utils.HParams.
    with torch.serialization.safe_globals([HParams]):
        model = TTS(config)
    story, texts = json.load(sys.stdin)
    settings = _STORY_DIRECT if story else _DIRECT
    with torch.inference_mode():
        for i, text in enumerate(texts):
            params = dict(settings, text=text, ref_audio_path=str(MODEL / 'refer.wav'))
            # Upstream may yield silence before raising: consume the complete run.
            (rate, wave), = model.run(params)
            sf.write(folder / f'{i}.wav', wave, rate, subtype='PCM_16')


def _guided(folder):
    import numpy as np
    import soundfile as sf
    import torch
    import torchaudio
    from module.mel_processing import spectrogram_torch
    from module.models import SynthesizerTrn
    from text import cleaned_text_to_sequence
    from text.cleaner import clean_text
    from transformers import HubertModel

    torch.set_num_threads(4)
    device = 'cuda' if torch.cuda.is_available() else 'cpu'
    print(f'曼波参考音色 · SoVITS v2 · {device}', flush=True)
    weights = torch.load(_PRETRAINED / 'gsv-v2final-pretrained/s2G2333k.pth',
                         map_location='cpu', weights_only=True)
    cfg = weights['config']
    data = cfg['data']
    rate, hop = data['sampling_rate'], data['hop_length']
    model = SynthesizerTrn(data['filter_length'] // 2 + 1, cfg['train']['segment_size'] // hop,
                           n_speakers=data['n_speakers'],
                           **dict(cfg['model'], version='v2', semantic_frame_rate='25hz'))
    model.load_state_dict(weights['weight'])
    del weights, model.enc_q  # Posterior encoder is only used during training.
    model.to(device).eval()
    encoder = HubertModel.from_pretrained(_PRETRAINED / 'chinese-hubert-base',
                                         local_files_only=True).to(device).eval()

    def spectrum(samples, hz):
        audio = torchaudio.functional.resample(samples, hz, rate).to(device)
        return spectrogram_torch(audio, data['filter_length'], rate, hop, data['win_length'], center=False)

    guide_rate, inputs = json.load(sys.stdin)
    with torch.inference_mode():
        reference = spectrum(*torchaudio.load(str(MODEL / 'refer.wav')))
        for i, (text, path) in enumerate(inputs):
            guide = torch.from_numpy(np.load(path, allow_pickle=False)).unsqueeze(0)
            audio = torchaudio.functional.resample(guide, guide_rate, 16000).to(device)
            features = encoder(audio).last_hidden_state.transpose(1, 2)
            codes = model.extract_latent(features)
            phones = cleaned_text_to_sequence(clean_text(text, 'zh', 'v2')[0], 'v2')
            # SoVITS averages reference embeddings equally. Weight the preset, not the waveforms.
            refs = [reference] * _MAMBO_WEIGHT + [spectrum(guide, guide_rate)]
            torch.manual_seed(_SEED)
            wave = model.decode(codes, torch.tensor([phones], device=device), refs, noise_scale=_NOISE)
            sf.write(folder / f'{i}.wav', wave[0, 0].cpu().numpy(), rate, subtype='PCM_16')


if __name__ == '__main__':
    mode, destination = sys.argv[1:]
    generate = {'pure': _direct, 'guided': _guided}[mode]
    verify(pure=mode == 'pure')
    sys.path[:0] = [str(ENGINE), str(_GSV)]
    generate(Path(destination))

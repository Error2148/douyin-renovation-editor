# 选人声和反应素材

先决定观众在哪个动作上该起疑、笑一下或看懂结果，再选素材。先看用户给的出镜和有权用于本次推广的本地资源（含剪映正式导出的音频、总混或授权图形），其次用随包基础库。如果最近的项目用过同一个问号、刹车、转场或音乐，不要按模板再贴一次；换成当事人的手势、声音、停顿或对应的另一种反应。没必要让观众每两秒认识一个新特效。

## 选人声

- **真人在讲话**：优先保留原话和嘴型。配音放到手部、现场和结果上。有效的真实一句吐槽，比用五个梗拼开头更好。原话带他人配乐、噪音或旧旁白时不要硬混。
- **授权的整段人声**：同一个人一口气讲完，导出不带音乐、音效的本地文件，用 `narration.track`。单条补录用 `narration.files`。配音、音乐、效果已混在一起的完整音轨用 `mix`，须从零开始覆盖全片，不改停顿。不要一句一换声线，不克隆真人。
- **选男声时**：同城服务、施工讲解优先试听刘飞 2.0；案例和故事可试听东方浩然 2.0。两者来自[豆包语音音色库](https://docs.volcengine.com/docs/DoubaoVoice/Tonelist-1?lang=zh)，不是离线模型。公开样音只供选声，不能剪进广告或随包转交。只有已获本项目商用和外部剪辑许可的正式录音才能导入。技能不调用在线接口、不上传客户材料、不扣费。
- **默认本地**：MeloTTS 单一中文女声。把“柜门怎么老是关不上？先别换门，你看这儿。”当成对一个人讲的话。不要写“第一步、第二步、三步让你焕然一新”。地名、数字、符号、尺寸先写成自然读法。不为换行、换屏加句号。先听不加音乐的整段，检查转折、连读、重音和收尾，别用音乐盖住违和感。

## 旁白复听：后半段没劲，先找从哪句话开始

1. **先听干声，再听同一处成片。** 用同一播放音量，接着听开头、转折和最后两句。干声有劲、混完才听不清，就把盖住字的配乐或音效压下去。别把整条片一起调响。
2. **分清是说法还是音量。** 一口气堆了服务、价格、工期和邀约，先删重复卖点。问完留半拍，答案重读有区别的词，比如“这家**只换橱柜**”。最后一句像跟面前的人说话，别拖成长尾。只在几个字上发虚，优先重读所在整句；有干声编辑条件时只提弱字，保留轻重和呼吸，不把每句末尾都抬高。
3. **核对字音和条件。** 把人名、地名、否定词、数字和单位连同前后几个字听一遍。把“有些项目不用搬”听成“不用搬”，就丢了条件。转写同音不等于念错，先对照原话；调过音高尤其要听人名的声调。不能试听就明确说只核过转写和时序。
4. **换语气不等于换人。** 包内只有一种女声，`narration.speed` 只能调语速。要换说话人，用另一份获准使用的录音。替换干声后重新对字幕；若只改语气，尽量保留已认可的文字、镜头和节奏。最后听导出的 MP4，不只听试音。

## 直接可用的随包库（非剪映热榜）

|叙事点|可选文件|合适的落点|
|---|---|---|
|人物出镜、老房回忆|`@/audio/guitar.wav`|让亲切的讲述带动节奏，结尾回本人。|
|同城服务、连续实操|`@/audio/beat.wav`|按动作变化打点，不为鼓点切掉关键步骤。|
|误会、轻吐槽|`@/audio/swing.wav`|配反问，不拿屋主、老人或预算开玩笑。|
|看错了、先别急|`@/stickers/peek.webp` 或 `@/audio/stop.wav`|答案前 0.4–0.8 秒；听起来像施工故障就去掉。|
|看这里|`@/stickers/arrow.webp`、`@/audio/pop.wav`|箭头朝右下，明确指向目标，物体移动就撤，不代替真实动作。|
|用前后反差揭晓|`@/stickers/shine.webp`、`@/audio/ding.wav` 或 `@/audio/reveal.wav`|对准露出结果的瞬间。图形和声音二选一先试。|
|真实穿门、推拉、换视角|`@/audio/whoosh.wav`|只配有运动的切点，别逐镜嗖一下。|

三枚透明动贴为本技能原创。声音来源为 CC0：[Catchy Swing · Doge](https://opengameart.org/content/catchy-swing)、[Perspire · JapanYoshiTheGamer](https://freesound.org/people/JapanYoshiTheGamer/sounds/713517/)、[Advertime · Rafael Krux](https://freepd.cn/music/track/advertime)、[Interface Sounds · Kenney](https://opengameart.org/content/interface-sounds)、[Air Woosh Move · Almitory](https://opengameart.org/content/air-woosh-move)。[MeloTTS](https://github.com/myshell-ai/MeloTTS) 的 [sherpa-onnx 转换包](https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/vits-melo-tts-zh_en.tar.bz2) 许可见 `voice/LICENSE`。自带 Python 和依赖的许可随运行环境保留。

原声转写、旁白字幕校时和成片回听使用阿里巴巴集团 FunAudioLLM 的 [SenseVoiceSmall](https://huggingface.co/FunAudioLLM/SenseVoiceSmall)（[sherpa-onnx 官方量化转换包](https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17.tar.bz2)）。请随模型保留来源、作者、模型名及 `asr/MODEL_LICENSE`。只在本地识别，不发送素材或训练个人声纹。

## 可选：剪映素材检索，插件优先

已安装且获准使用 [jianying-agent-tools](https://github.com/Error2148/jianying-agent-tools) 时，用它在本地查询候选，不启动剪映，不生成草稿。插件不随包分发，不要求每个使用者安装。在用户指定的插件目录执行，例如：

```powershell
.\jy.cmd search 甜美解说 --kind tone --free --commercial
.\jy.cmd search 网感口播 --kind sound --limit 5
.\jy.cmd search 疑问 --kind sticker --limit 5
.\jy.cmd search 轻快 --kind music --commercial --limit 5
```

1. 根据镜头换词：预期被打断搜「等一下、急停、愣住」，指出细节搜「圈画、手指、箭头」，揭晓搜「开灯、清脆、亮闪」。不要求找到某个固定 ID。只有实时榜单能支持“当下热门”的判断，本地缓存不能。
2. 搜到、能预览、显示免费、会员可用，都**不等于可商用或可二次分发**。插件只列候选，不能生成正式朗读、替当前账号取得授权或控制剪映正式导出。不要读凭据、绕权限、抓草稿或把 `preview` 写入计划。需要积分、额外付费或许可不符，换合规素材，不启动付费任务。
3. 只用实际有权用于此项目的成品或文件：核对使用主体、广告渠道、有效期、地区、署名和是否允许外部编辑。已授权本地文件直接填路径，可用正式导出视频的声轨作 `mix`；含有原贴纸的短镜头也可以作为 `shots` 的一个切段，注意它本身已带字或贴纸。只允许在客户端内用的，不单独抽出、不放进通用包。原生收尾确实必要且用户明确要求时才切到客户端。
4. 没有可用的指定资源就说明差异。默认方案不依赖鼠标，不代填登录和付费确认。只把原片中真实发生的动作当施工证据，网络反应片段不能冒充客户反应。

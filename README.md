# eprj3-lens 演示页

[介绍页](https://lens.madoka.site/) · [直接播放](https://lens.madoka.site/#video) · [工具源码](https://github.com/whycantiusemyname/eprj3-lens/tree/main) · [原片和复现包](https://github.com/whycantiusemyname/eprj3-lens/releases/tag/demo-iris)

本分支只存放网页、图像和构建脚本。发布时从公开的 `demo-iris` Release 取回原片，校验 SHA-256，在构建目录生成带前置索引的两份 MP4。手机默认 720p，电脑默认 1080p60。页面不加载第三方播放器、统计脚本或外部字体。

## 本地复现

安装 Python 3.10+、curl 和 Node.js。以下命令在 `gh-pages` 分支根目录执行。

```sh
python -m pip install imageio-ffmpeg==0.6.0
python prepare_media.py
node --check public/lens.js
```

已有同一份原片时可将其本地路径作为 `prepare_media.py` 的唯一参数。将 `public/` 作为静态站点根目录，启用字节范围请求。网页首屏不请求视频数据，打开播放器后才选流。例如，[`#video=57`](https://lens.madoka.site/#video=57) 可直接定位到「报错与重试」。

## 素材

首页 PCB 和器件特写来自演示片的 X-09 测试副本。原作是 q2h2 的[《USB3.0逻辑分析仪-16通道200MHz-CH32H417版》](https://oshwhub.com/q2h2/project_bszkxrnf)，按 [GPL-3.0](https://www.gnu.org/licenses/gpl-3.0.html) 发布。[开源测试副本重建说明](https://github.com/whycantiusemyname/eprj3-lens/blob/main/benchmarks/README.md#真实板复现)和[演示复现包](https://github.com/whycantiusemyname/eprj3-lens/releases/tag/demo-iris)记录了预置变更与核对步骤。钢网、走线示意图取自演示中仓库自带的合成示例。配乐《Trace》由 OpenAI Sound 生成并剪辑。

#嘉立创EDA AI生态热身赛

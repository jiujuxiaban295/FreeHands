# FreeHands 的网页界面

Next.js（Pages Router）+ React + Tailwind CSS，基础组件拷自 [Creative Tim UI](https://github.com/creativetimofficial/ui)（MIT）。

界面被导出成纯静态文件，提交在 `freehands/web/static/` 里，由 Python 服务原样发出。**运行 FreeHands 不需要 Node**；只有改界面的人才需要。

## 改界面

```bash
cd web
npm install          # 第一次
npm test             # 纯逻辑的单元测试（当前页推导、Markdown、袋鼠的帧）
npm run build        # 构建，并把产物发布到 ../freehands/web/static/
```

构建完用真实服务看效果：

```bash
python3 -m freehands web        # http://127.0.0.1:8765/
```

改完 `web/` 里的任何东西都要重新 `npm run build` 并把 `freehands/web/static/` 一起提交。`tests/test_web.py` 里有一条测试会比对源码和构建产物的指纹，忘了重新构建它会失败。

## 必须守住的几件事

Python 服务对每个响应都发 `Content-Security-Policy: default-src 'self'; style-src 'self'; script-src 'self'`，测试钉死了这串字符。所以：

- **不能有内联脚本和内联样式。** 用 Pages Router（导出的 HTML 里只有外链脚本），整个界面只在浏览器端渲染（`pages/index.tsx` 里的 `ssr: false`）。不要换成 App Router，它导出的 HTML 带内联脚本。
- **不联网。** 字体用系统字体，不用 `next/font`；不引外部图片、图标或样式。
- **动态文字只作为文本插入。** 不用 `dangerouslySetInnerHTML`；Markdown 只支持 `src/lib/mdparse.ts` 里那个安全子集。
- **主题** 是 `<html>` 上的 `data-theme`，由 `public/theme.js` 在首次绘制前设置，存在 `localStorage` 的 `freehands-theme` 里。

产品上的规矩见 `docs/design.md`：主界面只有人和 FreeHands 两方；FreeHands 只在人要读或要做事的时候说话；干活期间只有一行阶段；琥珀色只表示"等你"。

## 目录

| 路径 | 内容 |
|---|---|
| `src/pages/` | 唯一的一页，和 HTML 外壳 |
| `src/components/app/` | 界面：侧栏、打字台、输入区、小册子、工作记录、选文件夹 |
| `src/components/ui/` | 从 Creative Tim UI 拷来的基础组件，归本项目所有 |
| `src/lib/` | 接口封装、当前页推导（`pages.ts`）、Markdown、格式化 |
| `src/mascot/` | 像素袋鼠：帧数据和画到 canvas 上的组件 |
| `src/styles/` | 配色变量和打字台的样式 |
| `tools/publish.mjs` | 把构建产物拷进 Python 包并打上源码指纹 |
| `tools/pixel/` | 预览和生成像素帧的小工具 |

## 像素袋鼠

袋鼠是 48×48 的字符网格（`src/mascot/frames/`）：一个字符一个像素，`.` 是透明，第 37 行是它坐着的那条边。动画的每一帧只列出相对基准帧改动的行。

```bash
python3 tools/pixel/roo_anim.py preview src/mascot/frames/anim-idle.json /tmp/idle.html   # 并排看每一帧、看改了哪些像素
python3 tools/pixel/gen_done.py src/mascot/frames                                          # 重新生成"合上电脑"和"歇着"
```

| 动画 | 什么时候播 |
|---|---|
| `typing` | 在干活，或正在往纸垫上写字 |
| `idle` | 话说完了，等人看或确认 |
| `ask` | 有问题等人回答 |
| `flip` | 旧的一页翻进小册子的那一下（只播一次） |
| `done` | 交付说明写完，合上电脑（只播一次） |
| `rest` | 合着电脑歇着 |

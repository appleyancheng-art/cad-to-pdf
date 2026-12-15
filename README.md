# CAD 批量转 PDF

**Mac 版 AutoCAD 2026** · Python 3.11+ · v1.0.0（2026-12-15 发布） · [文档更新 2026-12-16](CHANGELOG.md)

一份 DWG 里排了多张图纸时，可以按图框一次导出。脚本在 AutoCAD 中打开原图的临时副本，按图签命名，生成独立 A3 PDF、带分组书签的合订本、分图 ZIP 和出图记录。

[首次安装](#安装) · [命令行示例](#cli) · [自定义图名](#profile) · [AI 助手使用说明](SKILL.md)

## 先确认要导出哪几张

例如，图纸排成两行，每行四张。安装后可以直接告诉本机的 AI 助手：

> 先识别 DWG 里的图框，把前两排、每排前四张的图名列给我。确认共 8 张后，再按图签命名并导出 PDF。

习惯用终端时，先运行下方的 `--inspect --all` 查看图框，再用 `--rows 1-2 --columns 1-4 --expected 8` 限定范围。张数不符时，程序会在打印前停下。图纸须位于模型空间，布局空间暂不支持。

**接入 AI 助手**　将本仓库安装为 `cad-to-pdf` 技能并加载 [SKILL.md](SKILL.md)，或从本机调用[命令行工具](#cli)。需要能控制 AutoCAD 图形界面的本地会话和 PyMuPDF，远程聊天窗口仅凭链接无法出图。脚本向标准输出写入一条 JSON 结果。

## 安装

在装有完整版 AutoCAD 2026 的 Mac 上执行。首次使用先启动并完成 AutoCAD 的登录和初始化。默认应用位置为 `/Applications/Autodesk/AutoCAD 2026/AutoCAD 2026.app`。

```sh
SKILL_DIR="$HOME/.codex/skills/cad-to-pdf"
git clone https://github.com/appleyancheng-art/cad-to-pdf.git "$SKILL_DIR"
python3 -m venv "$SKILL_DIR/.venv"
"$SKILL_DIR/.venv/bin/python" -m pip install -r "$SKILL_DIR/requirements.txt"
"$SKILL_DIR/.venv/bin/python" -I -B "$SKILL_DIR/scripts/cad_to_pdf.py" --doctor
```

新开 Codex 会话后，可直接说「把这份 CAD 的前两排转成 PDF，逐张命名，共 8 张」，也可以用 `$cad-to-pdf` 显式指定。其他支持 Agent Skills 的工具可把同一目录装到各自的技能目录。支持本地命令的代理可以直接使用下面的入口。

`--doctor` 只检查系统、默认安装位置与 Python 依赖。实际运行会用到「系统设置 → 隐私与安全性」中的辅助功能和自动化权限，允许发起操作的应用控制「系统事件」。脚本会临时切换输入法，在 AutoCAD 的工作副本中加载本仓库的 [plot.lsp](scripts/plot.lsp)，随后恢复输入法。若出现加载安全提示，核对本次脚本来源后手动处理。无需关闭安全保护或安装独立 MCP 服务。

<a id="cli"></a>
## 命令行

以下示例沿用上面的 `SKILL_DIR`。将 `DWG` 和 `OUT` 指向本机文件和输出目录。已配好依赖的 Python 也可以直接使用。

```sh
PY="$SKILL_DIR/.venv/bin/python"
CLI="$SKILL_DIR/scripts/cad_to_pdf.py"
DWG="$PWD/example.dwg"
OUT="$PWD/exports"

# 查看图框和识别到的名称，不打印
"$PY" -I -B "$CLI" "$DWG" --inspect --all

# 一次导出全部识别到的图框
"$PY" -I -B "$CLI" "$DWG" -o "$OUT" --all

# 前两排的第 1 到 4 列。少一张或多一张都会在打印前停止
"$PY" -I -B "$CLI" "$DWG" -o "$OUT" --rows 1-2 --columns 1-4 --expected 8

# 只取第 1 排第 2 张和第 3 排第 1 张
"$PY" -I -B "$CLI" "$DWG" -o "$OUT" --sheets 1:2,3:1 --project "样例工程" --expected 2
```

- 每次运行新建一个带时间的目录。`-o` 省略时写入当前工作目录下的 `CAD出图`。运行期间请勿切换 AutoCAD 文档或输入命令。
- 排号从上到下，列号在每排内从左到右，均从 1 开始。支持 `1,3-5`。`--sheets` 按图面顺序输出。`--all`、`--sheets`、排或列范围互斥。
- 进度写入标准错误。正常运行会向标准输出写入一条 JSON。导出成功时，退出码为 0，`ok` 为真，`mode` 为 `export`。`singles`、`pdf`、`zip`、`manifest` 分别给出分图目录、合订本、压缩包和出图记录的绝对路径。`detected` 与 `selected` 是识别和选中数量。`--inspect` 返回 `frames` 和 `selection`。参数错误或运行失败时退出码非零。
- 导出后检查空白页、纸型、分图与合订本的渲染一致性、书签和 ZIP 内文件内容。`warnings` 报告疑似重复页、未载入的外部参照和窗口异常。仍需留意原图是否缺参照或字体。

<a id="profile"></a>
## 本地命名配置

默认使用图签属性或图框内的候选标题，缺失或重名时补上排、列编号。若图名有固定规则，可在仓库外新建 JSON，使用 `--profile "/path/to/profile.json"`。所有字段均可省略。

```json
{
  "project": "样例工程",
  "rows": "1-2",
  "columns": "1-2",
  "expected": 4,
  "row_names": ["平面图", "立面图"],
  "column_names": ["东区", "西区"],
  "titles": {"2:2": "西区入口立面图"}
}
```

首张为 `01_样例工程_东区_平面图.pdf`。`row_names` 和 `column_names` 按原始排、列编号取值。`titles` 逐张覆盖自动名称。已为每张指定图名时加上 `--require-titles`，选中的任何坐标缺少标题都会在打印前报错。`--project` 优先于配置。显式范围替换配置中的全部选区和预期数量，要核对张数请同时传 `--expected`。

同一文件反复出图时，可将配置单独存为 `~/Library/Application Support/cad-to-pdf/profiles/<DWG 的 SHA-256>.json`。用 `shasum -a 256 "$DWG"` 可得到摘要。文件内容变化后不再匹配。未提供配置且没有本地匹配时，默认导出全部识别结果。`--no-profile` 可跳过本机配置。配置只包含数据。

## 适用范围与隐私

- 适用于模型空间的常见图框块和接近 A 系列比例的独立闭合矩形多段线。可识别部分由直线组成的块内边框、缩放及 90° 整数倍旋转。异形、深层嵌套、任意角度旋转、布局空间和不常见块名可能漏检。图框密集或尺寸差异大时，先用 `--inspect --all` 检查。
- 使用 AutoCAD PDF (High Quality Print) 和 ISO expand A3，自动横竖、居中、彩色适配纸张。固定比例、其他纸型、自定义打印样式、DXF 和无桌面服务器不在当前支持范围内。
- 脚本本地处理，使用随机命名的临时 DWG 副本。相对路径参照可能因副本位置变化而失效。已知字体替换、代理对象及参照提示可能被自动处理并记录。只有确认是本次副本才会尝试关闭，无法确认时保留临时目录并提示。原 DWG 不会由脚本保存或覆盖。
- 安装后运行脚本无需向本项目提交文件。图名、图框范围和本机路径可能出现在本地日志中。请勿把图纸、日志或本地配置提交到公开仓库。

## 验证与来源

```sh
cd "$SKILL_DIR"
"$SKILL_DIR/.venv/bin/python" -I -B -m unittest discover -s tests -v
```

离线测试使用程序生成的样例，覆盖图框排序、范围校验、命名、选区优先级及 PDF 打包。实际出图还需要在上述 Mac 环境中验证。相关代码来源见 [第三方声明](THIRD_PARTY_NOTICES.md)。

# qbox

[English](README.md) | [简体中文](README.zh-CN.md)

qbox 是一个用于准备、运行和后处理 Quantum ESPRESSO 工作流的命令行工具包，支持常见的 SCF、结构弛豫、NSCF、能带、PDOS、声子、分子动力学和收敛性扫描任务。

[0.1.7 更新说明](docs/releases/0.1.7.md) 介绍 SOC 赝势、计算记录和能带分析的变化。

[0.1.6 更新说明](docs/releases/0.1.6.md) 介绍 MPI 进程数输入界面中的资源提示。

[0.1.5 更新说明](docs/releases/0.1.5.md) 介绍任务列表内的前缀编辑和参数输入。

[0.1.4 更新说明](docs/releases/0.1.4.md) 介绍主菜单与子菜单的方向键选择、原编号输入和多选操作。

[0.1.3 更新说明](docs/releases/0.1.3.md) 包含任务 41 的 SOC 对比功能、CIF 对称性和氧化态标记修复。

## 安装（推荐）

同一 `qbox-<版本>-linux-installer.tar.gz` 支持个人与管理员安装。预先准备 Python 3.10+
（含 venv/pip）、Bash 4.4+，首次安装需联网下载科学依赖。用随包 `.sha256` 校验归档，
解压并进入安装包目录后执行：

```bash
# 普通账号；默认入口 $HOME/.local/share/qbox/bin/qbox
bash install.sh --user

# 自定义总目录；入口随之为 $HOME/software/qbox/bin/qbox
bash install.sh --user --prefix "$HOME/software/qbox" --python /absolute/path/to/python3

# 管理员；默认入口 /opt/qbox/bin/qbox
sudo bash install.sh --system
```

必须明确选择 `--user` 或 `--system`。安装器创建固定路径的专用 venv，安装包内 qbox
wheel 和 analysis / structure 科学依赖，验证后发布 `<prefix>/bin/qbox`。
按输出设置一次 PATH 后，新终端可直接运行 qbox，无需激活 Python；使用
`command -v qbox` 检查命令选择。管理员还会获得 `/etc/profile.d/` 配置示例。
不会自动修改 shell 文件；请保留 venv 及底层 Python，不要在安装后移动它们。

高级选项 `--bin-dir PATH` 可分离命令目录；已有无关入口不会被覆盖。
自行维护 Python 环境时，安装本地 wheel 后仍可使用原来的
`python -m qbox.install --bin-dir PATH`。两种模式、Python 准备、PATH、检查、升级及
核对归属后卸载的方法见[安装指南](docs/installation.md)和
[随包指南](packaging/lightweight/README.zh-CN.md)。安装器不替换系统 Python、不执行
apt/dnf。SHA256 是完整性检查，不是签名认证。

QE、MPI、Multiwfn、unfold.x 和赝势需单独准备。源码仓库的
[独立 Multiwfn 下载材料](third_party/Multiwfn/README.md)提供原始 ZIP、许可证及校验值。
单独下载解压后设置 `QBOX_MULTIWFN_HOME`；它不进入任何 qbox 安装归档、wheel 或 sdist，
也不会自动安装。

## 完整离线包（可选）

断网且没有适用 Python 环境时，可选用
`qbox-0.1.0-linux-x86_64-offline.tar.gz` 及 SHA256 文件。
它包含私有 CPython 3.12 和固定科学依赖，因此体积明显更大；仍不包含 Multiwfn。
安装、回滚和卸载见[离线指南](packaging/offline/README.zh-CN.md)，平台验收范围见
[实际验收记录](docs/releases/offline-validation.md)。这些记录只适用于所记录的
离线归档，不代表任意外部 Python 环境已经通过相同验收。

## 源码安装与构建

在完整仓库根目录、已激活的 Python 环境中执行：

```bash
python -m pip install '.[analysis,structure]'
python -m qbox.install
```

维护者构建 wheel 和统一轻量安装包：

```bash
python -m pip wheel --no-deps . -w dist/lightweight
python tools/build-lightweight-installer.py --wheel dist/lightweight/qbox-0.1.7-py3-none-any.whl --output dist/lightweight
```

构建器从 wheel 元数据读取版本，输出确定性归档及 `.sha256`；同名已有产物内容不同时拒绝覆盖。
analysis / structure extras 分别选择分析和结构处理依赖。
普通安装保留 `QBOX_PYTHON` / `QBOX_SHARED_ROOT` 配置；离线安装固定使用私有解释器。

## 配置

qbox 会从 `PATH` 中查找标准命令行工具。只有在需要显式指定安装位置时，才需要设置以下配置变量：

```bash
export QBOX_SHARED_ROOT=/path/to/shared-dependencies
export QBOX_PYTHON=/path/to/python3
export QBOX_MULTIWFN_HOME=/path/to/multiwfn
export QBOX_PSEUDO_ROOT=/path/to/pseudopotentials
export QBOX_QE_ENV_SCRIPT=/path/to/qe-environment.sh
export QBOX_ONEAPI_ENV_SCRIPT=/path/to/compiler-mpi-environment.sh
```

从源码目录运行 `./qbox` 时，也可在该目录的 `.qbox-local.sh` 中保存并 `export`
本机配置。此文件被 Git 忽略，不打入安装包；启动脚本会在进入主菜单或 `--task`
之前读取它。建议用 `export QBOX_PSEUDO_ROOT="${QBOX_PSEUDO_ROOT:-/path/to/pseudopotentials}"`
的写法，让命令行已指定的配置优先。直接 `python -m qbox` 或 `source qbox` 不读取此文件。

可以在启动 qbox 前自行 `module load` 所需 QE 版本。自动计算开始前，qbox 只检查该流程所需的命令和动态库；当前环境满足要求时，沿用当前 QE/MPI，不调用 module，也不加载配置的环境脚本。仅生成输入文件不会触发环境加载。

`QBOX_QE_ENV_SCRIPT` 和 `QBOX_ONEAPI_ENV_SCRIPT` 是可选的补充环境。仅在当前环境不足时，qbox 才尝试配置的 QE 脚本、module 选择和编译器/MPI 脚本。`QE_MODULE` 可指定缺少环境时要加载的模块，不会覆盖已满足要求的环境。

需要 `pw.x` 的流程仍检查 QE 版本严格大于 7.0。直接版本探测最多等待 5 秒，并清理探测进程；若未取得版本，使用当前环境的 `mpirun -np 1` 再探测一次，同样最多等待 5 秒，以兼容无法直接启动的 MPI 构建。取得版本后按该版本检查；两次均无法取得版本时停止计算，保留当前环境。

自动计算先确认 QE 运行环境（需要加载时先选择 CPU/GPU module），再输入并行数量。每个 MPI 进程数输入面板都显示本次流程的同一份资源采样结果，传统文本模式在首次询问前显示一次。CPU 模式显示机器在线物理核心总数，以及最近 0.25 秒采样估算的空闲物理核心数；超线程的同核逻辑 CPU 不重复计数。空闲估算按每个核心最忙的逻辑 CPU 折算剩余容量并向下取整。

GPU 模式只显示当前机器 GPU 数量和空闲 GPU 数量，使用有超时限制的 `nvidia-smi` 查询；无计算进程、采样利用率为零且允许计算的 GPU 计为空闲。这里统计驱动可见的物理设备，不是 CUDA 核心数或调度器分配额度。资源信息随负载变化，仅供参考；无法读取时显示“未知”。显示模式依据实际使用的 QE 程序和已加载 module 判断，保留用户预加载环境，不受尚未使用的 `QE_MODULE` 备用配置影响。输入值仍是传给 `mpirun -np` 的 MPI 进程数。全部计算步骤已完成且选择跳过时，不再加载环境或询问并行数量。

自动能带计算的 SCF、`pw.x` bands 和 `bands.x` 三步均从项目目录运行，使输入中的相对 `outdir` 路径指向同一份 SCF 保存数据。能带输入、日志、数据和图像仍放在 `BAND/` 中。

未设置 `QBOX_PYTHON` 或 `QBOX_MULTIWFN_HOME` 时，qbox 会分别从共享根目录下的 `python/bin/python3` 和 `multiwfn` 推导默认路径。显式设置的依赖路径始终优先。

## 使用方法

下列示例使用安装后的 `qbox` 命令；在源码仓库中运行时改用 `./qbox`。

查看可用的命令行选项：

```bash
qbox --help
```

启动交互式工作流菜单：

```bash
qbox
```

在交互终端中，主菜单用 **← / →** 切换分类，**↑ / ↓** 移动高亮，按 **Enter** 进入当前任务。
也可以在任意分类直接输入原编号（例如 `41`）再回车。输入数字只定位，按退格键可修改。
主菜单一次选择一项，按 **Esc** 或 **Q** 退出。

各工作流的子菜单也支持方向键和原编号，跳号的选项仍沿用原编号。
按 **Esc** 或 **Q** 取消或返回，按 **Tab** 查看原屏幕和所选项的完整内容。
Wannier90 计算项目可用 **空格** 勾选多项，也可以输入 `1 2` 等编号列表后回车确认。
带倒计时的菜单会在按键后停止计时。文件名、进程数、网格和能量范围等可在面板内输入。

选择任务 12–17 后，计算文件前缀会显示在任务列表下方。直接回车采用默认前缀，输入新值即可替换，
左右键可移动光标编辑。按 **Esc** 返回刚才选中的任务。输入框内的 `q` 是普通字符。

执行 `QBOX_MENU=plain qbox` 可使用传统数字菜单。管道、重定向及 `TERM=dumb` 自动使用文本模式。

直接运行可用的工作流操作：

```bash
qbox ACTION [INPUT ...]
```

使用 `qbox --version` 查看版本号。

列出任务编号和可读名称，或明确指定一个任务：

```bash
qbox --list
qbox --task scf sample.cif
qbox --task 12 sample.cif
```

编号 0–10 保持不变，新增 11 为 Wannier90 输入生成，原 11–37 顺延为 12–38。
命名任务、旧参数位置和 PW 快捷选项（例如 `qbox sample.cif 00`）保持兼容。
数字脚本请按[编号迁移表](docs/releases/wannier-inputs.md)更新。使用 `--task` 后，其余参数视为输入路径，不再解释为旧编号或快捷选项，
避免数字文件名与任务编号混淆；任务仍可能询问自身所需的参数。安装后也可通过
`python -m qbox` 启动。

## 选择赝势与检查计算结果

在 pw.x 输入菜单选 **10**，或在 MD 输入菜单选 **2**。方向键和数字均可选库，编号为 **1 SSSP、2 PD04、3 SG15、4 SOC（全相对论 UPF）**。第 4 项使用[全相对论库](docs/soc-pseudopotentials.md)。选库只改变赝势和对应的建议截断能。普通输入需要自行确认 `noncolin` 和 `lspinorb`，任务 41 可按下述模式自动设置。

- 任务 13–15 会检查两份 PW 输入的前缀、保存路径、物种、赝势和关键电子参数。上游步骤重算后会重新运行依赖它的步骤。重新使用旧项目时，请核对结构和赝势内容。
- 任务 16 输出 `gdir=1,2,3`、QE 实际方向和带极化量子的数值。沿积分方向用 `nppstr` 控制采样，另两个网格维度可单独加密。仅用于绝缘态。确定自发极化需要参考态与分支选择。
- 任务 17 保留输入中兼容的模守恒赝势。若标量 USPP/PAW 改用 PD04，请重新验证截断能。相对论模型使用不兼容赝势时会停止。
- 任务 18 的自动带边判定和任务 19 的展开流程只处理非自旋极化的标量输入。
- `projwfc.x` 若因进程网格过大报 `blk2cyc_zredist` 且提示 `nb less than the number of proc`，qbox 保留首轮日志并以相同 MPI 进程数、`-ndiag 1` 重试这一步一次。

### 分析前的数据核对

- 复用 PW 结果时，请保留对应 `.save` 目录里的电荷密度和 `data-file-schema.xml`。对 NSCF 和能带路径做后处理还需要对应阶段的波函数。若同名 UPF 的内容已更换，应重新计算，仅凭文件名无法识别此类变化。
- 任务 30 按 QE 物种标签统计价电子，扣除 `tot_charge`，按自旋模型推荐 `nbnd`，并保留已有的更大带数。转换后启用高详细度输出以便读取占据数。空带数是否收敛仍需单独检查。
- PDOS 优先使用手动指定的带边，其次读取 QE 能级或占据数。缺少这些信息时，用 DOS 阈值估计的带边会受展宽影响。遇到部分占据时，建议按费米能归零，或提供独立确认的带边。默认读取 QE 绝对能量轴。外部数据若已经减去费米能，使用 Python 绘图模块时可指定 `--energy-axis fermi-shifted`。
- 任务 24 按每个 k 点的能量顺序提取带边并检查带隙。仅能提取一侧时，缺失一侧的旧文件另存为 `*.dat.previous.*`。任务 18 需要两侧带边都可用才会拟合。
- 任务 29 按实际周期位置统计近邻，同一原子的不同镜像会分别计入。可在 `neighbor_report.txt` 核对平移向量。多个中心的近邻文件各带 `dopant_<物种><编号>_` 前缀。CIF 顺序与投影编号不一致时，请使用生成投影时的 QE 输入。

## 投影能带与 PDOS（任务 41）

在计算项目目录执行。可以从 SCF 输入启动，或让 qbox 从 CIF 按默认参数生成 SCF 输入。进入 41 后，选择 **1 不开启 SOC**、**2 开启 SOC** 或 **3 两组都计算**，再输入 MPI 进程数。前两项可单独选择是否加算 PDOS。批处理指定 `--np` 后用 `--soc off|on|both` 选择模式，省略 `--soc` 时沿用原 SCF 的自旋设置。

```bash
qbox 41 sample.scf.in
qbox --task fatband si.scf.in --np 4 --soc off
qbox --task fatband sample.cif --np 4 --soc on --pdos
qbox --task 41 CsPbBr3.scf.in --np 4 --soc both
qbox --task 41 --plot-only FATBAND/CsPbBr3 --project 'Cs:s,Br:p,Pb:p,Pb:s'
qbox --task fatband sample.scf.in --bands custom.bands.in --project 'Pb:p,Br:p,C:p,Pb:s' --np 4
qbox --task fatband --plot-only FATBAND/sample --project 'Organic=#9-32+#35,Framework=#1-8+#33-34'
```

- 第 3 项自动启用 PDOS，在 `noSOC/` 和 `SOC/` 分别完成 SCF、全网格 NSCF、网格投影、路径能带和路径投影。两组共用结构、赝势、路径和均匀网格，独立保存电荷密度和波函数。对非磁性输入，开启时同时设置 `noncolin`、`lspinorb`，从标量到旋量时将带数加倍。共线磁性输入需要先明确非共线磁性模型。
- 对比图 `Fatband_PDOS_comparison.{png,pdf,svg}` 位于两组的上级目录。上排关闭 SOC，下排开启 SOC，每排左侧为 Fatband、右侧为 PDOS。两排共用能量范围、DOS 刻度和轨道配色，能量零点按各组独立确定。`comparison.json` 记录两组能量基准、路径带隙和带隙变化（开减关）。重绘时指定上级目录即可重绘两排，指定某个子目录则只重绘该组。
- 选 2 或 3 时，CIF 直接使用[全相对论赝势库](docs/soc-pseudopotentials.md)。已有 SCF 若全部使用含 SOC 信息的 UPF，则保留原文件选择。否则 qbox 会尝试按元素从 `$QBOX_PSEUDO_ROOT/QE/SOC` 匹配整套赝势。若根目录名为 `current`，还会检查同级的 `soc/current`。选 1 时不自动换库。
- 可用 `--soc-pseudo-dir DIR` 或 `QBOX_SOC_PSEUDO_DIR` 指定优先使用的目录。按 UPF 文件头判定元素，每种元素需要唯一的全相对论候选。缺少或重复时，交互模式允许重选目录，批处理会在计算前报错。未配置自动库时，显式混用的原始输入会保留并提示标量物种。更换库后请核对泛函、价电子数、能带数和截断能。参见 [QE 自旋轨道耦合说明](https://www.quantum-espresso.org/Doc/pw_user_guide/node10.html)。
- 每次计算在 `FATBAND/<文件前缀>/` 新建独立的输入、日志和临时目录。已存在时使用带随机后缀的新目录。程序从项目根目录执行 SCF、路径上的 `pw.x` 和 `projwfc.x`，相对赝势路径以项目根目录为准。保留原有 SCF、能带和波函数文件。
- 路径优先采用 `--bands` 指定的输入，然后查找 `BAND/` 和当前目录中的同前缀 `.bands.in` 或 `.band.in`。只取其中的 `K_POINTS crystal_b` 或 `tpiba_b` 及 `nbnd`，以 SCF 为基础按所选模式调整 SOC。无路径时用 SeeK-path 在当前晶胞生成路径，每段至少 4 个间隔，间距不超过 0.04 Å⁻¹。若两份输入都未指定 `nbnd`，则按 SCF 实际带数增加至少 8 条、至少 50% 的空带余量。
- `--pdos` 在路径计算前增加均匀网格 NSCF 和投影步骤，沿用 SCF 的 `K_POINTS automatic` 网格和偏移，展开为全网格。请按体系收敛性选择网格。高斯核为 exp[−(ΔE/δ)²]/(√π δ)，δ = 0.005 Ry，能量步长为 0.005 eV。单算模式省略该选项时只运行投影能带。
- `--project` 默认按 QE 物种和角动量分组。可指定 `Si`、`Si:p`、`#2:s` 或 `组名=#1-5+#9`。原子从 1 开始，按实际 QE 输入顺序编号，示例中的编号需要按结构调整。同组重复轨道只计一次，不同组可以重叠。对 SOC 旋量按对应的角动量汇总。图中颜色代表所选组中权重最大的组，圆点直径正比于该组的原始权重。
- `fatband.csv` 保存逐态能量和未归一化的 Löwdin 投影权重，来自同一份 `atomic_proj.xml`。坐标和距离单位为 2π/alat。固定占据且可以确定分离的占据带与空带时，以路径带隙中点归零，输出 `band_edges.csv`。同一个 k 点、自旋通道内 0.1 meV 以内的近简并态在图中和带边表中取平均。带边比例的分母为全部轨道的已投影权重，不能解释为实空间电荷比例。路径带隙只覆盖所采样的路径。其余情况采用 SCF 费米能或最高占据能，缺失时保留原始能量。
- `fatband.png`、`fatband.pdf`、`summary.json` 和可选的 `pdos.csv` 写入结果目录。重绘时指定该目录，保留其中的输入、日志和投影 XML（包括 `tmp/<QE前缀>.save/atomic_proj.xml` 和可选的 `mesh.xml`）。已有 CSV 时会另外创建 `redraw-*` 子目录。重绘不启动 QE。

### 复用计算和重绘前的检查

- 任务 41 会核对 SCF、能带、网格与投影输入，按实际晶格检查路径、网格偏移，并比对投影日志与 XML。请保留每个步骤的原始 `.in`、`.out` 和投影 XML。同一日志中拼接多次运行、输入缺失或数据不匹配时，先恢复对应计算的文件再重绘。
- 任务 14 和 21 每个目录只放一次计算的原子投影。多个 `filpdos` 前缀需要分目录汇总。更新原子文件后请重新汇总，保留 `PDOS/pdos.out` 和 `*.pdos_tot` 可用于核对轨道表及投影总和。批处理会在数据更新后重绘。
- 只保留汇总表时，仍可在独立目录中重绘 `Si_tot.dat`、`Si_p.dat` 等文件。程序会检查数值和能量网格，此时无法核实投影来源。若需要根据 DOS 阈值估计带边，估计值会受展宽和导出的物种范围影响。

## Wannier90 输入生成

```bash
qbox --task wannier-input sample.cif
qbox --task wannier-input sample.scf.in
qbox --task wannier-input --config settings.json --conflict cancel
qbox kmesh 4 4 2 --format qe
```

先选择六类计算方向，再进入参数菜单编辑项目、来源与运行目录、名称与版本、网格、
能带与投影、能窗和专用参数。切换方向保留公共设置并替换任务开关。
目标为 Wannier90 3.1.0；完成检查与文件预览后写入当前目录。同名输入统一备份、改名或取消。
生成不启动 QE/Wannier90 计算；运行顺序与数据完整性提示写入随包 README。
可直接从 CIF 开始：选择方向后，优先读取当前目录中结构匹配的已有 SCF 输入；
找不到时才进入 QE 参数菜单生成 SCF 输入，再设置 Wannier 参数，无需预先完成 SCF 计算。
新生成的 SCF 输入也保存在当前目录，同名时须换名或取消。
详见[使用与迁移说明](docs/releases/wannier-inputs.md)。

## 声子计算

执行计算分组新增 **40) 声子计算**（`phonons`）。子菜单目前提供声子谱计算：

```bash
qbox --task phonons model.cif
qbox --task phonons model.scf.in
```

流程复用已有输入向导，依次执行 SCF → `ph.x` → `q2r.x` → `matdyn.x` → 声子谱绘图。
CIF 缺少配套 SCF 输入时进入 SCF 生成向导，生成后继续声子设置。
SCF 和 PH 分别设置 MPI 进程数；q2r 和 matdyn 使用串行执行。
所有阶段运行在当前项目的 `PHONON/` 子目录，目录内包含：

```text
PHONON/
├── <前缀>.scf.in、.ph.in、.q2r.in、.matdyn.in、.path.json
├── scf.out、ph.out、q2r.out、matdyn.out、plot.out
├── tmp/、<前缀>.dyn*、<前缀>.fc*、<前缀>.freq、<前缀>.freq.gp
└── <前缀>_phonon.png、<前缀>_phonon.svg
```

原始 SCF 不被修改：工作副本将 scratch 路径移入 `PHONON/`，赝势仍指向原来源解析的目录。
再次进入可复用已有输入并跳过有效完成的阶段，或选择全部重算。流程状态记录输入及必要
产物的变化；上游变化会使后续阶段失效。任何计算或绘图阶段失败均返回非零状态，并停止
尚未执行的下游阶段。Gamma 单点频率、IR 和 Raman 暂不提供执行入口。

开发验收可在加载 QE/MPI 环境后运行 `tools/verify-phonon-native.py --pseudo /path/to/Si.UPF`。
该脚本通过真实 qbox 入口从空目录测试完整链、续算和输入修改后的重新计算；小网格和低
截断能仅用于验证流程，不作为物性收敛参数。脚本不需要 Codex 或网络服务。
增加 `--from-cif` 可从只有 CIF 的长路径目录开始，额外覆盖真实 Multiwfn 转换及 SCF
输入向导；此模式还需配置好 Multiwfn。

## 声子谱绘图

主菜单绘图分组中的 **39) 绘制 QE 声子谱图** 会扫描当前目录全部 `*.freq.gp`，
分别输出 `<前缀>_phonon.png` 和 `<前缀>_phonon.svg`。也可指定一个文件：

```bash
qbox --task plot-phonons
qbox --task plot-phonons sic.freq.gp
```

自动识别时优先使用匹配的 `.path.json`；手动指定的配套文件会覆盖自动识别结果。
没有可用 JSON 时，尝试关联 `matdyn.in` 的路径端点、
各段点数及行尾 `! Γ`、`! X` 等标签。输入文件的 `flfrq` 必须指向对应数据，
展开后的点数也必须吻合。断开的路径分别绘制；负频率保留，纵轴为 cm⁻¹。
只有 `.freq.gp` 也可以绘图，此时使用数值横轴，不凭曲线猜测高对称点名称。

新生成的 MATDYN 输入在高对称点坐标行尾写入标签，并用 `qbox:path-v1` 注释
记录分段边界和 Γ 保护点。因此，即使没有 JSON，配套输入也能恢复标签、分段和
需要排除的保护点；这些注释不改变 QE 的数值输入。旧输入不会被自动改写。
标签按采样行号映射到 `.freq.gp` 的横坐标，配套 `.freq` 用于核验 q 点与频率。
同一 Γ 点可能对应不同方向的极限，不能按重复 q 坐标去重。

交互菜单可指定其他路径文件，或按原始数据行号手动设置标签和断点（空行、注释不计数）。
手动设置替代自动路径设置；断点编号表示新线段的第一行。例如：

```bash
python -m qbox.postprocess.phonon_plot -i sic.freq.gp --ticks '1:Γ,21:X,22:M,42:Γ' --breaks 22
```

该 Python 模块支持 `--directory` 批量绘图以及 `--matdyn` / `--path` 指定配套文件，
也兼容已有的 `.freq + .path.json` 用法。批量任务中某个文件无效时，其他文件继续绘制，
最终返回非零状态并汇总失败数。

## 模块布局与开发

- `qbox`：源码启动器，同时兼容 Bash `source` 调用。
- `src/qbox/cli.py`、`registry.py`：入口参数和统一任务注册表。
- `src/qbox/io/`：结构转换、QE 输入解析、准备和校验。
- `src/qbox/postprocess/`：能带、态密度、光学、有效质量及 unfolding 算法。
- `src/qbox/legacy/`：按领域拆分的 Bash 兼容工作流，保留 QE/MPI 执行、文件事务及交互。

Python 算法可安全导入，并提供 `main(argv=None)` 入口。这是渐进式迁移：计算流程
编排目前仍使用 Bash，尚不是全 Python 重写。新增算法应放入 Python 模块，不再嵌入
主文件。详细边界及后续迁移原则见[架构说明](docs/architecture.md)。

使用包含科学计算依赖的 Python 运行回归测试：

```bash
QBOX_PYTHON=/path/to/python3 bash tests/run.sh
```

测试通过固定样例验证输出、菜单、任务分发、失败传播、清理和 Python 模块行为，
不运行生产 QE 计算。
构建 wheel 后，可在具备分析依赖的环境中执行
`python tools/verify-wheel.py dist/qbox-0.1.7-py3-none-any.whl`，验证独立临时目录安装。

## 引用

如果 qbox 对你的工作有所帮助，请使用 [`CITATION.cff`](CITATION.cff) 引用本软件。

维护者：waler。

## 许可证

qbox 采用 MIT 许可证发布，详见 [`LICENSE`](LICENSE)。

单独提供的 Multiwfn 下载材料遵循其原始许可证，不属于 qbox 的 MIT 授权范围。

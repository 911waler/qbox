# Fully relativistic pseudopotentials in qbox

Choose **4 SOC** under pw.x setting **10** or MD setting **2**. The Wannier90 CIF
wizard uses the same PW menu. Selecting the table leaves spin settings unchanged.
Task 41 can select the table automatically and set the spin flags.

For a portable installation, put one fully relativistic UPF per element directly under
`$QBOX_PSEUDO_ROOT/QE/SOC`. A site with a versioned root such as
`/data/pseudos/current` can keep a separate `/data/pseudos/soc/current` link.
The portable directory takes precedence. The calculation records the resolved
directory and the selected filenames in its own QE inputs.

To prepare the 70-element PseudoDojo fully relativistic NC PBE 0.4 standard
table from a source checkout, download the [UPF archive](https://www.pseudo-dojo.org/pseudos/nc-fr-04_pbe_standard_upf.tgz)
and the [corresponding metadata](https://raw.githubusercontent.com/PseudoDojo/ONCVPSP-PBE-FR-PDv0.4/7aa01a3fcf5ad226caf25bd387a9be9612be9f27/standard.djson).
Choose a writable root and a new target directory.

```bash
python3 tools/prepare-soc-library.py nc-fr-04_pbe_standard_upf.tgz \
    "${QBOX_PSEUDO_ROOT:?}/QE/SOC" --hints standard.djson
(cd "$QBOX_PSEUDO_ROOT/QE/SOC" && sha256sum -c SHA256SUMS)
```

The tool checks the pinned archive and metadata, UPF element identities,
the PBE and full relativity flags, and the spin-orbit projectors and wavefunctions.
The optional `--hints` file supplies the [normal cutoff hints in Hartree](https://www.pseudo-dojo.org/faq.html).
For CIF inputs qbox takes the highest hint among the selected elements, converts
it to Ry and uses four times that value for the charge-density cutoff of these
norm-conserving UPFs. Verify convergence for your system. For an existing SCF,
qbox preserves the cutoffs and warns when the selected table recommends a higher
wavefunction cutoff. Check any explicit band count against the new valences.

```bash
qbox --task 41 sample.cif --np 4 --soc both
qbox --task 41 sample.scf.in --np 4 --soc on --soc-pseudo-dir ./other-FR
```

## 中文使用说明

在 pw.x 参数第 10 项或 MD 第 2 项中选 **4 SOC**，也可以用方向键选择。
Wannier90 从 CIF 新建 SCF 时使用同一 pw.x 菜单。这些菜单只选库，保留自旋设置。
缺少元素或校验失败时会给出提示，不会静默混用标量赝势。

把全相对论 UPF 直接放在 `$QBOX_PSEUDO_ROOT/QE/SOC` 下，每种元素一份。若赝势根目录是
`/data/pseudos/current`，也可独立维护 `/data/pseudos/soc/current`。上面的命令可从
PseudoDojo 官方归档建立 70 种元素的 PBE 全相对论模守恒库。脚本只写入新目录。

任务 41 选择 2 或 3 即可自动选库。显式指定目录时，命令行参数优先于环境变量
`QBOX_SOC_PSEUDO_DIR`。选择 3 时，两组共用同一套 UPF。若某种元素不在表内，
请另选覆盖全部元素的全相对论库。选择 1 时沿用原赝势。原 SCF、CIF 和路径文件均保留。

用 `--hints` 建库后，CIF 输入取参与计算的元素中最大的 normal 建议值，从 Hartree 换算成 Ry，
并按该库的模守恒类型设置 `ecutrho = 4 × ecutwfc`。已有 SCF 保留原截断能。更换赝势后，
请根据价电子数复核 `nbnd`，并对截断能和网格做收敛测试。

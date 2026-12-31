"""Exercise menu navigation and the real Bash/TTY boundary without running QE."""

import fcntl
import os
from pathlib import Path
import select
import struct
import subprocess
import sys
import tempfile
import termios
import time
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
from qbox.registry import TASKS
from qbox.terminal_menu import CANCEL, Field, Menu, TaskMenu


class MenuTests(unittest.TestCase):
    def test_all_task_ids_wait_for_enter_and_match_registry(self):
        for task in TASKS:
            menu = Menu()
            for digit in str(task.id):
                self.assertIsNone(menu.press(digit))
            self.assertEqual(menu.items[menu.row][2], task.slug)
            self.assertEqual(menu.press("\n"), str(task.id))

    def test_arrows_visit_each_task_once_and_wrap_in_both_directions(self):
        menu = Menu()
        visited = []
        for _ in TASKS:
            visited.append(menu.press("\n"))
            menu.press("down")
        self.assertCountEqual(visited, [str(task.id) for task in TASKS])
        self.assertEqual(menu.press("\r"), "0")
        for code in reversed(visited):
            menu.press("up")
            self.assertEqual(menu.press("\n"), code)
        menu.press("right")
        menu.press("end")
        self.assertEqual(menu.press("\n"), "41")
        menu.press("left")
        self.assertEqual(menu.press("\n"), "0")

    def test_invalid_id_never_runs_previous_selection(self):
        menu = Menu()
        for key in "49\n":
            self.assertIsNone(menu.press(key))
        self.assertFalse(any(style == "focus" for style, _ in menu.lines(80, 24)))
        menu.press("\x7f")
        menu.press("1")
        self.assertEqual(menu.press("\n"), "41")

    def test_number_can_be_retyped_after_invalid_entry(self):
        menu = Menu()
        for key in "99\n41":
            self.assertIsNone(menu.press(key))
        self.assertEqual(menu.press("\n"), "41")

    def test_submenu_arrows_and_numbers_are_equivalent(self):
        for index in range(3):
            menu = Menu("SOC", ("off", "on", "both"))
            for _ in range(index):
                menu.press("down")
            self.assertEqual(menu.press("\n"), str(index + 1))
            menu.press(str(3 - index))
            self.assertEqual(menu.press("\n"), str(3 - index))

    def test_sparse_ids_and_cancel_do_not_fall_back_to_position(self):
        menu = Menu("Functional", entries=[("1", "PBE"), ("2", "PBE0"), ("4", "HSE06")],
                    default="2", cancel="b")
        menu.press("down")
        self.assertEqual(menu.press("\n"), "4")
        menu.press("3")
        self.assertIsNone(menu.press("\n"))
        self.assertEqual(menu.press("escape"), "b")

    def test_multiple_choices_accept_typed_lists_and_space(self):
        menu = Menu("Projects", ["a", "b", "c"], checked=["1"])
        menu.press("down")
        menu.press(" ")
        self.assertEqual(menu.press("\r"), "1 2")
        for char in "3,1":
            menu.press(char)
        self.assertEqual(menu.press("\r"), "3 1")
        for char in " 1":
            menu.press(char)
        self.assertIsNone(menu.press("\r"))

    def test_safe_default_and_control_characters_in_filenames(self):
        menu = Menu("Overwrite", entries=[("1", "test\x1b[2J.in"), ("0", "Cancel")], default="0")
        self.assertEqual(menu.press("\r"), "0")
        self.assertNotIn("\x1b", "".join(text for _, text in menu.lines(80, 24)))

    def test_field_editing_and_defaults(self):
        field = Field("前缀", "SiC-4H-11714", kind="prefix")
        self.assertEqual(field.press("\r"), "SiC-4H-11714")
        for key in ["left", "\x7f", "9", "end", "q"]:
            field.press(key)
        self.assertEqual(field.press("\r"), "SiC-4H-11794q")
        field.press("\x15")
        for key in "abc/def":
            field.press(key)
        self.assertIsNone(field.press("\r"))
        self.assertIn("前缀", field.error)
        field = Field("路径")
        for key in "样品 q1.cif":
            field.press(key)
        self.assertEqual(field.press("\r"), "样品 q1.cif")
        self.assertIs(field.press("escape"), CANCEL)

    def test_all_prefix_tasks_support_override_and_back(self):
        for code in ("12", "13", "14", "15", "16", "17"):
            menu = TaskMenu("SiC")
            for key in code + "\r":
                self.assertIsNone(menu.press(key))
            self.assertIsNone(menu.press("escape"))
            self.assertEqual(menu.items[menu.row][0], code)
            for key in "\rquartz":
                self.assertIsNone(menu.press(key))
            self.assertEqual(menu.press("\r"), code + "\tquartz")

    def test_resource_lines_fit_small_terminals_and_remain_after_errors(self):
        report = "当前机器物理核心总数：128\n估算空闲物理核心数：0"
        field = Field("请输入 pw.x 使用的 MPI 进程数 N1。", "", "positive", report)
        for height in (6, 7, 10, 24):
            lines = field.lines(40, height)
            self.assertLessEqual(len(lines), height)
            self.assertIn("focus", dict(lines))
            for label in report.splitlines():
                self.assertIn(label, "".join(text for _, text in lines))
        field.press("0")
        field.press("\r")
        shown = "".join(text for _, text in field.lines(80, 24))
        self.assertIn("请输入正整数", shown)
        self.assertIn("估算空闲物理核心数：0", shown)
        self.assertNotIn("物理核心", "".join(t for _, t in Field("K 点加密倍数", "3", "positive").lines(80, 24)))

    def test_small_terminal_scrolls_with_the_selection(self):
        menu = Menu()
        menu.press("end")
        for rows in (7, 10, 12, 24):
            lines = menu.lines(48, rows)
            self.assertLessEqual(len(lines), rows)
            self.assertIn("Wannier90", next(text for style, text in lines if style == "focus"))


class TerminalTests(unittest.TestCase):
    def launch(self, *args, **settings):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.master, self.slave = os.openpty()
        self.addCleanup(os.close, self.master)
        self.addCleanup(os.close, self.slave)
        self.resize(80, 24)
        self.saved = termios.tcgetattr(self.slave)
        env = dict(os.environ, TERM="xterm-256color", QBOX_PYTHON=sys.executable,
                   QBOX_MENU="auto", QBOX_TEST_MODE="0", HOME=temp.name)
        env.update(settings)
        self.proc = subprocess.Popen(
            list(args) or [ROOT / "qbox"], cwd=temp.name, env=env,
            stdin=self.slave, stdout=self.slave, stderr=self.slave,
        )
        self.addCleanup(self.proc.wait, 5)
        self.addCleanup(self.proc.kill)
        self.buffer = b""

    def resize(self, width, height):
        fcntl.ioctl(self.slave, termios.TIOCSWINSZ, struct.pack("HHHH", height, width, 0, 0))

    def expect(self, message):
        target = message.encode()
        deadline = time.monotonic() + 10
        while target not in self.buffer:
            timeout = deadline - time.monotonic()
            if timeout <= 0 or not select.select([self.master], [], [], timeout)[0]:
                self.fail(f"Missing {message!r} in {self.buffer[-500:].decode(errors='replace')!r}")
            self.buffer += os.read(self.master, 65536)
        before, _, self.buffer = self.buffer.partition(target)
        return before

    def finish(self, status=0):
        self.assertEqual(self.proc.wait(timeout=10), status)
        self.assertEqual(termios.tcgetattr(self.slave), self.saved)

    def test_prefix_in_same_panel_preserves_task_and_validates_in_place(self):
        script = """
            source "$1"
            touch SiC-4H-11714.cif
            qe_generate_pwin_for_task() { echo "selected=$1"; return 1; }
            qe_main SiC-4H-11714.cif
        """
        self.launch("bash", "-c", script, "test", ROOT / "qbox")
        self.expect("输入文件生成")
        os.write(self.master, b"12\r")
        self.assertNotIn(b"\x1b[?1049l", self.expect("计算文件前缀"))
        self.expect("SiC-4H-11714")
        os.write(self.master, b"../bad\r")
        self.assertNotIn(b"\x1b[?1049l", self.expect("前缀只能"))
        os.write(self.master, b"\x1b")
        self.assertNotIn(b"\x1b[?1049l", self.expect("qbox --task scf"))
        os.write(self.master, b"\r\r")
        self.expect("selected=SiC-4H-11714")
        self.finish(1)

    def test_no_prefix_default_and_escape_do_not_create_work(self):
        self.launch()
        self.expect("输入文件生成")
        os.write(self.master, b"17\r\r")
        self.expect("请填写计算文件前缀")
        os.write(self.master, b"\x1b")
        self.expect("qbox --task optics")
        os.write(self.master, b"q")
        self.finish()
        self.assertFalse((self.root / "Epsilon").exists())

    def test_direct_prefix_and_structure_can_be_cancelled(self):
        self.launch("bash", "-c", 'touch sample.cif; exec "$1" --task 12 sample.cif', "test", ROOT / "qbox")
        self.expect("计算文件前缀")
        os.write(self.master, b"\r")
        self.expect("sample.scf.in")
        self.expect("qbox   参数输入")
        os.write(self.master, b"\x1b")
        self.finish()
        self.assertFalse((self.root / "sample.scf.in").exists())

    def test_chinese_filename_and_q_remain_editable_text(self):
        self.launch()
        self.expect("输入文件生成")
        os.write(self.master, b"41\r")
        self.expect("qbox   参数输入")
        os.write(self.master, "样品q.cif\r".encode())
        self.expect("找不到输入文件 样品q.cif")
        self.finish(1)

    def test_epsilon_field_escape_keeps_previous_value(self):
        self.launch(ROOT / "qbox", "--task", "9")
        self.expect("epsilon.x 输入文件设置")
        os.write(self.master, b"1\r")
        self.expect("计算文件前缀。直接回车使用")
        os.write(self.master, b"unused\x1b")
        self.expect("epsilon.x 输入文件设置")
        os.write(self.master, b"0\r")
        self.finish()
        self.assertNotIn("unused", (self.root / "epsilon.in").read_text())

    def test_band_mpi_fields_show_one_resource_sample_in_both_panels(self):
        script = """
            source "$1"
            mkdir BAND
            cat > sample.scf.in <<'SCF'
&CONTROL prefix='sample', calculation='scf' /
&SYSTEM ibrav=1, A=5, ntyp=1, nat=1, ecutwfc=20 /
ATOMIC_SPECIES
Si 28 Si.upf
ATOMIC_POSITIONS crystal
Si 0 0 0
K_POINTS automatic
2 2 2 0 0 0
SCF
            echo '<PP_HEADER element="Si" z_valence="4" functional="PBE"/>' >Si.upf
            sed -i "s/prefix=/pseudo_dir='.', prefix=/" sample.scf.in
            sed -e "s/'scf'/'bands'/" -e '/K_POINTS/,$d' sample.scf.in >BAND/sample.bands.in
            printf 'K_POINTS crystal_b\\n2\\n0 0 0 10\\n0 0 .5 1\\n' >>BAND/sample.bands.in
            echo "&bands prefix='sample' /" >BAND/bands.in
            qe_ensure_band_inputs() { :; }
            qe_ask_recalculate_band_completed() { echo no; }
            qe_ensure_runtime_for() { :; }
            qe_report_compute_resources() {
                echo sampled >> samples
                echo ' 当前机器物理核心总数：128' >&2
                echo ' 估算空闲物理核心数：126' >&2
            }
            qe_main 13 sample.scf.in
        """
        self.launch("bash", "-c", script, "test", ROOT / "qbox")
        self.expect("计算文件前缀")
        os.write(self.master, b"\r")
        for index in (1, 2):
            self.expect("\x1b[?1049h")
            panel = self.expect("Enter 确认")
            for text in (f"MPI 进程数 N{index}", "当前机器物理核心总数：128", "估算空闲物理核心数：126"):
                self.assertIn(text.encode(), panel)
            os.write(self.master, b"8\r" if index == 1 else b"\x1b")
        self.finish()
        self.assertEqual((self.root / "samples").read_text().splitlines(), ["sampled"])

    def test_fatband_mpi_gpu_report_and_default(self):
        script = """
            source "$1"
            touch sample.scf.in
            qe_ensure_runtime_for() { :; }
            qe_report_compute_resources() {
                echo ' 当前机器 GPU 数量：4' >&2
                echo ' 空闲 GPU 数量：未知' >&2
            }
            qe_main 41 sample.scf.in
        """
        self.launch("bash", "-c", script, "test", ROOT / "qbox")
        self.expect("自旋轨道耦合")
        os.write(self.master, b"1\r")
        self.expect("\x1b[?1049h")
        panel = self.expect("Enter 确认")
        self.assertIn("当前机器 GPU 数量：4".encode(), panel)
        self.assertIn("空闲 GPU 数量：未知".encode(), panel)
        self.assertNotIn("物理核心".encode(), panel)
        os.write(self.master, b"\r")
        self.expect("同时计算均匀网格 PDOS")
        os.write(self.master, b"q")
        self.finish()
        self.assertFalse((self.root / "FATBAND").exists())

    def test_integer_editor_validates_and_returns_only_answer(self):
        script = """
            source "$1"
            qe_menu_terminal=1
            answer=$(qe_prompt_positive_int_default "MPI 进程数" 16) || exit $?
            echo "result=$answer"
        """
        self.launch("bash", "-c", script, "test", ROOT / "qbox")
        self.expect("MPI 进程数")
        os.write(self.master, b"0\r")
        self.expect("请输入正整数")
        os.write(self.master, b"\x1524\r")
        self.expect("result=24")
        self.finish()

    def test_numeric_dispatch_leaves_pasted_filename_for_workflow(self):
        self.launch()
        self.expect("输入文件生成")
        os.write(self.master, b"41\rmissing.scf.in\r")
        self.expect("\x1b[?1049l")
        self.expect("找不到输入文件 missing.scf.in")
        self.finish(1)

    def test_arrow_dispatch_resize_and_submenu_return(self):
        self.launch()
        self.expect("Enter")
        os.write(self.master, b"\x1b[C")
        self.assertNotIn(b"\x1b[2J", self.expect("[执行计算]"))
        self.resize(48, 12)
        self.expect("2 / 5")
        os.write(self.master, b"\x1b[F\x1b[A\r")
        self.expect("请选择声子计算任务")
        os.write(self.master, b"\x1b[B\r")
        self.expect("输入文件生成")
        os.write(self.master, b"q")
        self.expect("\x1b[?25h\x1b[?1049l")
        self.finish()
        self.assertFalse((self.root / "PHONON").exists())

    def test_fatband_cancel_does_not_start_work(self):
        script = """
            source "$1"
            qe_ensure_runtime_for() { :; }
            touch sample.scf.in
            qe_main 41 sample.scf.in
        """
        self.launch("bash", "-c", script, "test", ROOT / "qbox")
        self.expect("自旋轨道耦合")
        os.write(self.master, b"\x1b")
        self.expect("\x1b[?1049l")
        self.finish()
        self.assertFalse((self.root / "FATBAND").exists())

    def test_soc_library_is_fourth_choice_and_accepts_arrows(self):
        script = """
            source "$1"
            mkdir -p QE/SOC
            echo '<PP_HEADER element="C" has_so="T" relativistic="full"/>' >QE/SOC/C.upf
            export QBOX_PSEUDO_ROOT="$PWD" QBOX_SOC_PSEUDO_DIR=""
            declare -A pwin_soc_files=()
            ntyp=1
            atmtype[1]=C
            qe_select_pseudolib || exit 1
            echo "chosen:$pseudolib:${pwin_soc_files[C]}"
        """
        self.launch("bash", "-c", script, "test", ROOT / "qbox")
        self.expect("全相对论 UPF")
        os.write(self.master, b"\x1b[B" * 3 + b"\r")
        self.expect("chosen:SOC:C.upf")
        self.finish()

    def test_pw_sparse_functional_and_advanced_diagonalization(self):
        script = """
            source "$1"
            qe_prepare_structure_context() { QE_STRUCT_INPUT=$1; }
            qe_pwin_cutoff_label() { echo 'default'; }
            touch sample.cif
            qe_main sample.cif
        """
        self.launch("bash", "-c", script, "test", ROOT / "qbox")
        for prompt, key in (
            ("输入文件生成", b"0\r"), ("请选择需要生成的 pw.x", b"1\r"),
            ("pw.x   energy", b"3\r"), ("选择理论方法 / 泛函", b"3\r"),
            ("请重新输入", b"4\r"), ("当前：HSE06", b"12\r"),
            ("pw.x 高级设置", b"6\r"), ("diagonalization 设置", b"1\r"),
            ("对角化算法", b"\x1b[B\r"), ("pw.x 高级设置", b"q"),
            ("pw.x   energy", b"14\r"), ("输入文件生成", b"q"),
        ):
            self.expect(prompt)
            os.write(self.master, key)
        self.finish()
        self.assertFalse((self.root / "sample.scf.in").exists())

    def test_phonon_advanced_back_and_cancel(self):
        self.launch(ROOT / "qbox", "--task", "2", ROOT / "tests/fixtures/expected/pw/water.scf.in")
        for prompt, key in (
            ("声子计算   选择体系", b"\x1b[B\r"), ("声子计算   选择目标", b"1\r"),
            ("声子输入   设置摘要", b"1\r"), ("声子输入   高级设置", b"0\r"),
            ("声子输入   设置摘要", b"q"), ("声子计算   选择目标", b"q"),
            ("声子计算   选择体系", b"q"),
        ):
            self.expect(prompt)
            os.write(self.master, key)
        self.finish()
        self.assertFalse(list(self.root.glob("*.in")))

    def test_cancel_python_band_plot_prompt(self):
        script = ("from qbox.postprocess.band_plot import ask_zero_reference; "
                  "assert ask_zero_reference() is None")
        self.launch(sys.executable, "-c", script, PYTHONPATH=str(ROOT / "src"), MPLBACKEND="Agg")
        self.expect("请选择能量零点")
        os.write(self.master, b"q")
        self.finish()

    def test_cancel_plot_scope_returns_without_plotting(self):
        self.launch()
        self.expect("输入文件生成")
        os.write(self.master, b"20\r")
        self.expect("绘图数据位置")
        os.write(self.master, b"q")
        self.expect("输入文件生成")
        os.write(self.master, b"q")
        self.finish()
        self.assertFalse(list(self.root.glob("*.png")))

    def test_pp_arrows_from_main_create_selected_file(self):
        self.launch()
        (self.root / "sample.scf.in").write_text("&CONTROL prefix='sample' /\n&SYSTEM nspin=2 /\n")
        self.expect("输入文件生成")
        os.write(self.master, b"6\r")
        self.expect("pp.x 后处理类型")
        os.write(self.master, b"\x1b[B\r")
        self.finish()
        self.assertIn("plot_num        = 6", (self.root / "spinden.pp.in").read_text())
        self.assertFalse((self.root / "chgden.pp.in").exists())

    def test_bands_numeric_and_arrow_navigation_updates_setting(self):
        self.launch(ROOT / "qbox", "--task", "7", "sample")
        self.expect("设置 lsym")
        os.write(self.master, b"1\r")
        self.expect("bands.x 对称性分析")
        os.write(self.master, b"\x1b[B\r")
        self.expect("当前：.true.")
        os.write(self.master, b"0\r")
        self.finish()
        self.assertIn(".true.", (self.root / "bands.in").read_text())

    def test_ldos_menu_toggle_and_shortcut(self):
        self.launch()
        self.expect("输入文件生成")
        os.write(self.master, b"5\r")
        self.expect("请选择 projwfc.x")
        os.write(self.master, b"2\r")
        self.expect("LDOS 输入文件设置")
        os.write(self.master, b"1\r")
        self.expect("切换当前目录")
        os.write(self.master, b"\r")
        self.expect("LDOS 输入文件设置")
        os.write(self.master, b"4\r")
        self.expect("LDOS 分层方向")
        os.write(self.master, b"x\r")
        self.expect("LDOS 分层方向：x")
        os.write(self.master, b"q")
        self.expect("输入文件生成")
        os.write(self.master, b"q")
        self.finish()
        self.assertFalse((self.root / "ldos.in").exists())

    def test_wannier_projects_and_escape(self):
        self.launch()
        self.expect("输入文件生成")
        os.write(self.master, b"11\r")
        self.expect("Wannier90   选择计算方向")
        os.write(self.master, b"1\r")
        self.expect("计算项目与生成模式")
        os.write(self.master, b"1\r")
        self.expect("空格勾选")
        os.write(self.master, b"\x1b[B \r")
        self.expect("请选择这次从哪里开始")
        os.write(self.master, b"\r")
        self.expect("计算项目与生成模式")
        os.write(self.master, b"q")
        self.expect("输入文件生成")
        os.write(self.master, b"q")
        self.finish()

    def test_captured_menu_answers_and_timeout(self):
        script = """
            source "$1"
            qe_menu_terminal=1
            result=$(qe_prompt_plot_data_scope BAND) || exit $?
            export QE_ENERGY_REFERENCE_TIMEOUT=1 QE_ENERGY_REFERENCE_DEFAULT_CHOICE=3
            zero=$(qe_prompt_energy_reference BAND) || exit $?
            printf 'result=%s/%s\\n' "$result" "$zero"
        """
        self.launch("bash", "-c", script, "test", ROOT / "qbox")
        self.expect("绘图数据位置")
        os.write(self.master, b"\t")
        self.expect("按任意键返回菜单")
        os.write(self.master, b" 2\r")
        self.expect("秒后使用默认项")
        self.expect("result=calcdir/vbm")
        self.finish()

    def test_plain_submenu_in_dumb_terminal(self):
        self.launch(ROOT / "qbox", "--task", "6", TERM="dumb")
        self.assertNotIn(b"\x1b[", self.expect("自旋密度"))
        (self.root / "sample.scf.in").write_text("&CONTROL prefix='sample' /\n&SYSTEM nspin=2 /\n")
        os.write(self.master, b"2\r")
        self.finish()
        self.assertTrue((self.root / "spinden.pp.in").exists())

    def test_interrupt_restores_terminal(self):
        self.launch()
        self.expect("输入文件生成")
        os.write(self.master, b"\x03")
        self.expect("\x1b[?25h\x1b[?1049l")
        self.finish(130)

    def test_plain_menu_in_tty(self):
        self.launch(QBOX_MENU="plain")
        self.assertNotIn(b"\x1b[", self.expect("请输入功能编号"))
        os.write(self.master, b"41\rmissing.scf.in\r")
        self.expect("找不到输入文件 missing.scf.in")
        self.finish(1)


if __name__ == "__main__":
    unittest.main()

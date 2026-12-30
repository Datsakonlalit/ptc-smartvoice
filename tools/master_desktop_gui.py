from pathlib import Path
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import webbrowser

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from tools import master_manager_core as core


MAROON = "#800020"
MAROON_DARK = "#620018"
BG_LIGHT = "#F8FAFC"
CARD_BG = "#FFFFFF"
BORDER_COLOR = "#E2E8F0"
TEXT_MAIN = "#0F172A"
TEXT_MUTED = "#475569"
SUCCESS_GREEN = "#059669"


class SmartVoiceDesktopSetupApp:
    def __init__(self, root: tk.Tk, base_dir: Path = ROOT_DIR) -> None:
        self.root = root
        self.base_dir = Path(base_dir).resolve()
        self.env_path = self.base_dir / ".env"
        self._logo_img = None

        self.root.title("ระบบควบคุมบอร์ดเสียงตามสายระยะไกล — วิทยาลัยเทคนิคแพร่")
        self.root.geometry("1080x760")
        self.root.minsize(960, 680)
        self.root.configure(bg=BG_LIGHT)

        ico_path = self.base_dir / "static" / "ptc_remote_setup.ico"
        if not ico_path.is_file():
            ico_path = self.base_dir / "static" / "ptc_logo.ico"
        if ico_path.is_file():
            try:
                self.root.iconbitmap(str(ico_path))
            except tk.TclError:
                pass

        self._configure_styles()
        self._build_header()
        self._build_tabs()
        self._load_initial_state()
        self._schedule_live_board_poll()

    def _configure_styles(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("TFrame", background=BG_LIGHT)
        style.configure("Card.TFrame", background=CARD_BG, relief="solid", borderwidth=1)
        style.configure("TLabel", background=BG_LIGHT, foreground=TEXT_MAIN, font=("Segoe UI", 10))
        style.configure("Card.TLabel", background=CARD_BG, foreground=TEXT_MAIN, font=("Segoe UI", 10))
        style.configure("Muted.TLabel", background=CARD_BG, foreground=TEXT_MUTED, font=("Segoe UI", 9))
        style.configure("Section.TLabel", background=CARD_BG, foreground=MAROON, font=("Segoe UI", 11, "bold"))
        style.configure("TNotebook", background=BG_LIGHT, borderwidth=0)
        style.configure("TNotebook.Tab", padding=(14, 8), font=("Segoe UI", 10, "bold"))
        style.map("TNotebook.Tab", background=[("selected", CARD_BG)], foreground=[("selected", MAROON)])
        style.configure("Primary.TButton", background=MAROON, foreground="#FFFFFF", font=("Segoe UI", 10, "bold"), padding=(12, 6))
        style.map("Primary.TButton", background=[("active", MAROON_DARK)])
        style.configure("Action.TButton", font=("Segoe UI", 9, "bold"), padding=(10, 5))

    def _build_header(self) -> None:
        header = tk.Frame(self.root, bg=MAROON, height=68)
        header.pack(fill="x", side="top")
        header.pack_propagate(False)

        left = tk.Frame(header, bg=MAROON)
        left.pack(side="left", padx=16, pady=8)

        png_path = self.base_dir / "static" / "ptc_remote_setup.png"
        if not png_path.is_file():
            png_path = self.base_dir / "static" / "ptc_logo.png"
        if png_path.is_file():
            try:
                from PIL import Image, ImageTk

                im = Image.open(png_path).convert("RGBA")
                im.thumbnail((48, 48))
                self._logo_img = ImageTk.PhotoImage(im)
                self.root.iconphoto(True, self._logo_img)
                logo_lbl = tk.Label(left, image=self._logo_img, bg=MAROON, bd=0)
                logo_lbl.pack(side="left", padx=(0, 12))
            except Exception:
                pass

        title_box = tk.Frame(left, bg=MAROON)
        title_box.pack(side="left")
        tk.Label(
            title_box,
            text="ระบบควบคุมและติดตั้งบอร์ดเสียงตามสาย",
            bg=MAROON,
            fg="#FFFFFF",
            font=("Segoe UI", 14, "bold"),
        ).pack(anchor="w")
        tk.Label(
            title_box,
            text="วิทยาลัยเทคนิคแพร่ • ศูนย์จัดการระยะไกล",
            bg=MAROON,
            fg="#FDE2E8",
            font=("Segoe UI", 9),
        ).pack(anchor="w")

        right = tk.Frame(header, bg=MAROON)
        right.pack(side="right", padx=16)

        self.var_server_badge = tk.StringVar(value="เครื่องแม่: กำลังตรวจ...")
        self.var_ts_badge = tk.StringVar(value="ลิงก์ระยะไกล: กำลังตรวจ...")
        tk.Label(right, textvariable=self.var_server_badge, bg="#FFFFFF", fg=MAROON, font=("Segoe UI", 9, "bold"), padx=10, pady=4).pack(side="left", padx=4)
        tk.Label(right, textvariable=self.var_ts_badge, bg="#FFFFFF", fg=TEXT_MAIN, font=("Segoe UI", 9, "bold"), padx=10, pady=4).pack(side="left", padx=4)
        ttk.Button(right, text="รีเฟรช", style="Action.TButton", command=self._refresh_status).pack(side="left", padx=(8, 0))

    def _build_tabs(self) -> None:
        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill="both", expand=True, padx=14, pady=12)

        self.tab_master = ttk.Frame(self.notebook)
        self.tab_ssh = ttk.Frame(self.notebook)
        self.tab_child = ttk.Frame(self.notebook)
        self.tab_migrate = ttk.Frame(self.notebook)

        self.notebook.add(self.tab_master, text="  1. ตั้งค่าเครื่องแม่และลิงก์  ")
        self.notebook.add(self.tab_ssh, text="  2. ควบคุมบอร์ดระยะไกล (ตั้งค่า / Wi-Fi / ไอพี)  ")
        self.notebook.add(self.tab_child, text="  3. ควบคุมโซนลำโพงและเสียง  ")
        self.notebook.add(self.tab_migrate, text="  4. สำรองและย้ายเครื่อง  ")

        self._build_master_tab()
        self._build_ssh_tab()
        self._build_child_tab()
        self._build_migrate_tab()

        self.var_status_bar = tk.StringVar(value="พร้อมใช้งาน")
        status_bar = tk.Label(self.root, textvariable=self.var_status_bar, bg="#E2E8F0", fg=TEXT_MAIN, anchor="w", padx=14, pady=5, font=("Segoe UI", 9))
        status_bar.pack(fill="x", side="bottom")

    def _build_master_tab(self) -> None:
        card_net = ttk.Frame(self.tab_master, style="Card.TFrame", padding=14)
        card_net.pack(fill="x", padx=8, pady=(8, 10))
        ttk.Label(card_net, text="ที่อยู่เครือข่ายเครื่องแม่ (LAN & นอกวง LAN)", style="Section.TLabel").grid(row=0, column=0, columnspan=4, sticky="w", pady=(0, 8))

        self.var_lan_ip = tk.StringVar(value=core.get_local_lan_ip())
        self.var_ts_ip = tk.StringVar(value="-")
        self.var_funnel_url = tk.StringVar(value="-")

        ttk.Label(card_net, text="LAN IP (วงเดียวกัน):", style="Card.TLabel").grid(row=1, column=0, sticky="w", pady=3)
        ttk.Entry(card_net, textvariable=self.var_lan_ip, width=28, state="readonly").grid(row=1, column=1, sticky="w", padx=8)
        ttk.Button(card_net, text="คัดลอก", command=lambda: self._copy(self.var_lan_ip.get())).grid(row=1, column=2, padx=4)

        ttk.Label(card_net, text="Tailscale IP (ข้ามวง):", style="Card.TLabel").grid(row=2, column=0, sticky="w", pady=3)
        ttk.Entry(card_net, textvariable=self.var_ts_ip, width=28, state="readonly").grid(row=2, column=1, sticky="w", padx=8)
        ttk.Button(card_net, text="คัดลอก", command=lambda: self._copy(self.var_ts_ip.get())).grid(row=2, column=2, padx=4)

        ttk.Label(card_net, text="ลิงก์เว็บ (ใช้ได้ทั้งใกล้/ไกล):", style="Card.TLabel").grid(row=3, column=0, sticky="w", pady=3)
        ttk.Entry(card_net, textvariable=self.var_funnel_url, width=48, state="readonly").grid(row=3, column=1, sticky="w", padx=8)
        ttk.Button(card_net, text="คัดลอก", command=lambda: self._copy(self.var_funnel_url.get())).grid(row=3, column=2, padx=4)
        ttk.Button(card_net, text="เปิดเว็บ", command=self._open_public_web).grid(row=3, column=3, padx=4)

        self.var_ts_hostname = tk.StringVar(value="ptc-phrae")
        ttk.Label(card_net, text="ตั้งชื่อลิงก์เว็บ (Hostname):", style="Card.TLabel").grid(row=4, column=0, sticky="w", pady=3)
        ttk.Entry(card_net, textvariable=self.var_ts_hostname, width=28).grid(row=4, column=1, sticky="w", padx=8)
        ttk.Button(card_net, text="เปลี่ยนชื่อลิงก์", command=self._apply_tailscale_hostname).grid(row=4, column=2, padx=4)

        card_env = ttk.Frame(self.tab_master, style="Card.TFrame", padding=14)
        card_env.pack(fill="x", padx=8, pady=(0, 10))
        ttk.Label(card_env, text="ตั้งค่าไฟล์ .env และความปลอดภัย", style="Section.TLabel").grid(row=0, column=0, columnspan=4, sticky="w", pady=(0, 8))

        self.var_admin_user = tk.StringVar(value="admin")
        self.var_admin_pass = tk.StringVar(value="")
        self.var_api_key = tk.StringVar(value="")
        self.var_node_token = tk.StringVar(value="")
        self.var_show_pass = tk.BooleanVar(value=False)

        ttk.Label(card_env, text="ADMIN_USERNAME:", style="Card.TLabel").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(card_env, textvariable=self.var_admin_user, width=32).grid(row=1, column=1, sticky="w", padx=8)

        ttk.Label(card_env, text="ADMIN_PASSWORD:", style="Card.TLabel").grid(row=2, column=0, sticky="w", pady=4)
        self.ent_admin_pass = ttk.Entry(card_env, textvariable=self.var_admin_pass, width=32, show="*")
        self.ent_admin_pass.grid(row=2, column=1, sticky="w", padx=8)
        self.btn_toggle_pass = ttk.Button(card_env, text="แสดง", command=self._toggle_password_visibility)
        self.btn_toggle_pass.grid(row=2, column=2, padx=4)

        ttk.Label(card_env, text="PA_API_KEY:", style="Card.TLabel").grid(row=3, column=0, sticky="w", pady=4)
        ttk.Entry(card_env, textvariable=self.var_api_key, width=52).grid(row=3, column=1, sticky="w", padx=8)
        ttk.Button(card_env, text="สุ่มใหม่", command=lambda: self.var_api_key.set(core.generate_secret(24))).grid(row=3, column=2, padx=4)
        ttk.Button(card_env, text="คัดลอก", command=lambda: self._copy(self.var_api_key.get())).grid(row=3, column=3, padx=4)

        ttk.Label(card_env, text="NODE_TOKEN:", style="Card.TLabel").grid(row=4, column=0, sticky="w", pady=4)
        ttk.Entry(card_env, textvariable=self.var_node_token, width=52).grid(row=4, column=1, sticky="w", padx=8)
        ttk.Button(card_env, text="สุ่มใหม่", command=lambda: self.var_node_token.set(core.generate_secret(24))).grid(row=4, column=2, padx=4)
        ttk.Button(card_env, text="คัดลอก", command=lambda: self._copy(self.var_node_token.get())).grid(row=4, column=3, padx=4)

        btn_row = ttk.Frame(self.tab_master, padding=(8, 4))
        btn_row.pack(fill="x")
        ttk.Button(btn_row, text="บันทึก .env & เปิด Tailscale Funnel", style="Primary.TButton", command=self._save_master_and_funnel).pack(side="left", padx=(0, 8))
        ttk.Button(btn_row, text="เปิดเซิร์ฟเวอร์", style="Action.TButton", command=self._start_server).pack(side="left", padx=4)
        ttk.Button(btn_row, text="หยุดเซิร์ฟเวอร์", style="Action.TButton", command=self._stop_server).pack(side="left", padx=4)
        ttk.Button(btn_row, text="เปิด Dashboard", style="Action.TButton", command=lambda: webbrowser.open("http://127.0.0.1:8000")).pack(side="left", padx=4)
        ttk.Button(btn_row, text="เปิด Firewall 8000", style="Action.TButton", command=self._open_firewall).pack(side="left", padx=4)
        ttk.Button(btn_row, text="ติดตั้ง Tailscale", style="Action.TButton", command=self._install_tailscale).pack(side="left", padx=4)
        ttk.Button(btn_row, text="ตั้ง Auto-Start", style="Action.TButton", command=self._enable_autostart).pack(side="left", padx=4)
        ttk.Button(btn_row, text="สร้างไอคอน Desktop", style="Action.TButton", command=self._create_shortcut).pack(side="left", padx=4)

    def _build_child_tab(self) -> None:
        card_gen = ttk.Frame(self.tab_child, style="Card.TFrame", padding=14)
        card_gen.pack(fill="x", padx=8, pady=8)
        ttk.Label(card_gen, text="สร้างคำสั่งติดตั้งบอร์ดลูก Orange Pi (setup/child-orangepi)", style="Section.TLabel").grid(row=0, column=0, columnspan=4, sticky="w", pady=(0, 8))

        self.var_zone_name = tk.StringVar(value="Zone 1")
        self.var_net_mode = tk.StringVar(value="lan")
        self.var_master_host = tk.StringVar(value=core.get_local_lan_ip())
        self.var_gpio_pin = tk.StringVar(value="PA20")
        self.var_ts_authkey = tk.StringVar(value="")
        self.var_child_cmd = tk.StringVar(value="")

        ttk.Label(card_gen, text="ชื่อโซน:", style="Card.TLabel").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(card_gen, textvariable=self.var_zone_name, width=26).grid(row=1, column=1, sticky="w", padx=8)

        ttk.Label(card_gen, text="ขา Relay:", style="Card.TLabel").grid(row=1, column=2, sticky="w", pady=4)
        ttk.Combobox(card_gen, textvariable=self.var_gpio_pin, values=("PA20", "PA6"), width=12, state="readonly").grid(row=1, column=3, sticky="w", padx=8)

        ttk.Label(card_gen, text="โหมดเครือข่าย:", style="Card.TLabel").grid(row=2, column=0, sticky="w", pady=4)
        mode_frame = ttk.Frame(card_gen, style="Card.TFrame")
        mode_frame.grid(row=2, column=1, columnspan=3, sticky="w", padx=8)
        ttk.Radiobutton(mode_frame, text="วง LAN เดียวกัน (เร็วสุด ไม่ต้องใช้เน็ต)", variable=self.var_net_mode, value="lan", command=self._on_mode_change).pack(side="left", padx=(0, 12))
        ttk.Radiobutton(mode_frame, text="นอกวง LAN — Tailscale Mesh (100.x.x.x)", variable=self.var_net_mode, value="tailscale", command=self._on_mode_change).pack(side="left", padx=(0, 12))
        ttk.Radiobutton(mode_frame, text="นอกวง LAN — Funnel WSS (ไม่ต้องลง Tailscale)", variable=self.var_net_mode, value="funnel", command=self._on_mode_change).pack(side="left")

        ttk.Label(card_gen, text="Master IP / Host:", style="Card.TLabel").grid(row=3, column=0, sticky="w", pady=4)
        ttk.Entry(card_gen, textvariable=self.var_master_host, width=38).grid(row=3, column=1, sticky="w", padx=8)

        ttk.Label(card_gen, text="Tailscale AuthKey (ถ้ามี):", style="Card.TLabel").grid(row=3, column=2, sticky="w", pady=4)
        ttk.Entry(card_gen, textvariable=self.var_ts_authkey, width=24).grid(row=3, column=3, sticky="w", padx=8)

        ttk.Label(card_gen, text="คำสั่งติดตั้ง 1-Command:", style="Card.TLabel").grid(row=4, column=0, sticky="w", pady=6)
        ttk.Entry(card_gen, textvariable=self.var_child_cmd, width=76, state="readonly").grid(row=4, column=1, columnspan=2, sticky="we", padx=8)
        cmd_btns = ttk.Frame(card_gen, style="Card.TFrame")
        cmd_btns.grid(row=4, column=3, sticky="w")
        ttk.Button(cmd_btns, text="สร้างคำสั่ง", style="Primary.TButton", command=self._generate_child_cmd).pack(side="left", padx=2)
        ttk.Button(cmd_btns, text="คัดลอก", command=lambda: self._copy(self.var_child_cmd.get())).pack(side="left", padx=2)

        card_list = ttk.Frame(self.tab_child, style="Card.TFrame", padding=12)
        card_list.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        top_row = ttk.Frame(card_list, style="Card.TFrame")
        top_row.pack(fill="x", pady=(0, 8))
        self.var_nodes_summary = tk.StringVar(value="รายการบอร์ดลูก: กำลังทำงาน 0 เครื่อง | ปิดอยู่ 0 เครื่อง")
        ttk.Label(top_row, textvariable=self.var_nodes_summary, style="Section.TLabel").pack(side="left")
        ttk.Button(top_row, text="รีเฟรช", command=self._refresh_nodes).pack(side="right", padx=2)
        ttk.Button(top_row, text="เสียง +10%", command=lambda: self._adjust_selected_node_volume(10)).pack(side="right", padx=2)
        ttk.Button(top_row, text="เสียง −10%", command=lambda: self._adjust_selected_node_volume(-10)).pack(side="right", padx=2)
        ttk.Button(top_row, text="เปิด/ปิดรับประกาศ", command=self._toggle_selected_node).pack(side="right", padx=2)
        ttk.Button(top_row, text="เปิดรีเลย์", command=lambda: self._relay_selected_node(1)).pack(side="right", padx=2)
        ttk.Button(top_row, text="ปิดรีเลย์", command=lambda: self._relay_selected_node(0)).pack(side="right", padx=2)
        ttk.Button(top_row, text="ลบบอร์ดลูก", command=self._delete_selected_node).pack(side="right", padx=2)

        cols = ("node_id", "name", "online", "activity", "relay", "volume", "ip", "enabled", "cpu_temp")
        self.tree_nodes = ttk.Treeview(card_list, columns=cols, show="headings", height=8)
        headers = {
            "node_id": "Node ID",
            "name": "ชื่อโซน",
            "online": "สถานะ",
            "activity": "กิจกรรม",
            "relay": "ไฟแอมป์",
            "volume": "เสียง",
            "ip": "IP",
            "enabled": "รับประกาศ",
            "cpu_temp": "CPU (°C)",
        }
        for col, label in headers.items():
            self.tree_nodes.heading(col, text=label)
            self.tree_nodes.column(col, width=96, anchor="center")
        self.tree_nodes.tag_configure("online", background="#ECFDF5", foreground="#065F46")
        self.tree_nodes.tag_configure("offline", background="#FEF2F2", foreground="#991B1B")
        self.tree_nodes.pack(fill="both", expand=True)

    def _build_ssh_tab(self) -> None:
        card_conn = ttk.Frame(self.tab_ssh, style="Card.TFrame", padding=14)
        card_conn.pack(fill="x", padx=8, pady=8)
        ttk.Label(card_conn, text="เชื่อมต่อบอร์ดในวงแลนระยะไกล (กรอกชื่อผู้ใช้และรหัสผ่าน)", style="Section.TLabel").grid(row=0, column=0, columnspan=4, sticky="w", pady=(0, 8))

        self.var_ssh_host = tk.StringVar(value="192.168.1.142")
        self.var_ssh_user = tk.StringVar(value="root")
        self.var_ssh_pass = tk.StringVar(value="")
        self.var_clean_old = tk.BooleanVar(value=True)
        self.var_ssh_info = tk.StringVar(value="ยังไม่ได้ตรวจสอบบอร์ด")

        ttk.Label(card_conn, text="เลขไอพีบอร์ดในวงแลน:", style="Card.TLabel").grid(row=1, column=0, sticky="w", pady=4)
        self.cmb_ssh_host = ttk.Combobox(card_conn, textvariable=self.var_ssh_host, width=30)
        self.cmb_ssh_host.grid(row=1, column=1, sticky="w", padx=8)
        ttk.Button(card_conn, text="สแกนหาบอร์ดในวงแลน", command=self._scan_lan_hosts).grid(row=1, column=2, padx=4)
        ttk.Button(card_conn, text="ตรวจเครือข่ายบอร์ด", style="Action.TButton", command=self._ssh_inspect).grid(row=1, column=3, padx=4)

        ttk.Label(card_conn, text="ชื่อผู้ใช้เข้าบอร์ด:", style="Card.TLabel").grid(row=2, column=0, sticky="w", pady=4)
        ttk.Entry(card_conn, textvariable=self.var_ssh_user, width=22).grid(row=2, column=1, sticky="w", padx=8)

        ttk.Label(card_conn, text="รหัสผ่านเข้าบอร์ด:", style="Card.TLabel").grid(row=2, column=2, sticky="w", pady=4)
        ttk.Entry(card_conn, textvariable=self.var_ssh_pass, width=24, show="*").grid(row=2, column=3, sticky="w", padx=8)

        ttk.Label(card_conn, textvariable=self.var_ssh_info, style="Muted.TLabel").grid(row=3, column=0, columnspan=4, sticky="w", pady=(6, 0))

        card_ip = ttk.Frame(self.tab_ssh, style="Card.TFrame", padding=14)
        card_ip.pack(fill="x", padx=8, pady=(0, 8))
        ttk.Label(card_ip, text="กำหนดหรือเปลี่ยนเลขไอพีถาวรของบอร์ด", style="Section.TLabel").grid(row=0, column=0, columnspan=4, sticky="w", pady=(0, 8))

        self.var_static_iface = tk.StringVar(value="wlan0")
        self.var_static_cidr = tk.StringVar(value="192.168.1.142/24")
        self.var_static_gw = tk.StringVar(value="192.168.1.1")
        self.var_static_dns = tk.StringVar(value="8.8.8.8 1.1.1.1")

        ttk.Label(card_ip, text="การ์ดเครือข่าย:", style="Card.TLabel").grid(row=1, column=0, sticky="w", pady=4)
        self.cmb_static_iface = ttk.Combobox(card_ip, textvariable=self.var_static_iface, values=("eth0", "wlan0"), width=14)
        self.cmb_static_iface.grid(row=1, column=1, sticky="w", padx=8)

        ttk.Label(card_ip, text="เลขไอพีถาวร / ซับเน็ต:", style="Card.TLabel").grid(row=1, column=2, sticky="w", pady=4)
        ttk.Entry(card_ip, textvariable=self.var_static_cidr, width=24).grid(row=1, column=3, sticky="w", padx=8)

        ttk.Label(card_ip, text="เกตเวย์ (เราเตอร์):", style="Card.TLabel").grid(row=2, column=0, sticky="w", pady=4)
        ttk.Entry(card_ip, textvariable=self.var_static_gw, width=20).grid(row=2, column=1, sticky="w", padx=8)

        ttk.Label(card_ip, text="ดีเอ็นเอส:", style="Card.TLabel").grid(row=2, column=2, sticky="w", pady=4)
        ttk.Entry(card_ip, textvariable=self.var_static_dns, width=24).grid(row=2, column=3, sticky="w", padx=8)

        row_ip_btn = ttk.Frame(card_ip, style="Card.TFrame")
        row_ip_btn.grid(row=3, column=0, columnspan=4, sticky="w", pady=(8, 0))
        ttk.Checkbutton(row_ip_btn, text="ล้างไฟล์เก่าก่อนติดตั้ง", variable=self.var_clean_old).pack(side="left", padx=(0, 10))
        ttk.Button(row_ip_btn, text="ล็อก / เปลี่ยนไอพีบนบอร์ด", style="Action.TButton", command=self._ssh_apply_static_ip).pack(side="left", padx=(0, 8))
        ttk.Button(row_ip_btn, text="ติดตั้งเป็นบอร์ดลูกอัตโนมัติ", style="Primary.TButton", command=self._ssh_auto_setup).pack(side="left", padx=(0, 8))
        ttk.Button(row_ip_btn, text="ล้างไฟล์เก่าบนบอร์ด", command=self._ssh_cleanup_board).pack(side="left")

        card_lite = ttk.Frame(self.tab_ssh, style="Card.TFrame", padding=14)
        card_lite.pack(fill="x", padx=8, pady=(0, 8))
        ttk.Label(card_lite, text="ติดตั้งและควบคุมบอร์ดเครื่องแม่ (ไวไฟจำถาวร + เปิดเครื่องรันเอง + ย้ายบอร์ด)", style="Section.TLabel").grid(row=0, column=0, columnspan=4, sticky="w", pady=(0, 8))

        self.var_wifi_ssid = tk.StringVar(value="")
        self.var_wifi_pass = tk.StringVar(value="")
        self.var_lite_ts_hostname = tk.StringVar(value="ptc-master")

        ttk.Label(card_lite, text="ชื่อไวไฟ (2.4GHz):", style="Card.TLabel").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(card_lite, textvariable=self.var_wifi_ssid, width=24).grid(row=1, column=1, sticky="w", padx=8)

        ttk.Label(card_lite, text="รหัสผ่านไวไฟ:", style="Card.TLabel").grid(row=1, column=2, sticky="w", pady=4)
        ttk.Entry(card_lite, textvariable=self.var_wifi_pass, width=24, show="*").grid(row=1, column=3, sticky="w", padx=8)

        ttk.Label(card_lite, text="ชื่อลิงก์ระยะไกล:", style="Card.TLabel").grid(row=2, column=0, sticky="w", pady=4)
        ttk.Entry(card_lite, textvariable=self.var_lite_ts_hostname, width=24).grid(row=2, column=1, sticky="w", padx=8)

        row_lite_btn = ttk.Frame(card_lite, style="Card.TFrame")
        row_lite_btn.grid(row=3, column=0, columnspan=4, sticky="w", pady=(8, 0))
        ttk.Button(row_lite_btn, text="ตั้งไวไฟจำถาวร + กันหลุด", style="Action.TButton", command=self._ssh_configure_wifi_always_on).pack(side="left", padx=(0, 8))
        ttk.Button(row_lite_btn, text="ติดตั้งเป็นเครื่องแม่ (เปิดเครื่องรันเอง)", style="Primary.TButton", command=self._ssh_setup_master_lite).pack(side="left")

        row_remote_btn = ttk.Frame(card_lite, style="Card.TFrame")
        row_remote_btn.grid(row=4, column=0, columnspan=4, sticky="w", pady=(6, 0))
        ttk.Button(row_remote_btn, text="เช็กสถานะบอร์ดและแรม", command=self._ssh_check_master_health).pack(side="left", padx=(0, 6))
        ttk.Button(row_remote_btn, text="เปิดลิงก์ระยะไกล", style="Action.TButton", command=self._ssh_enable_tailscale_funnel).pack(side="left", padx=(0, 6))
        ttk.Button(row_remote_btn, text="สำรองข้อมูลย้ายบอร์ด (.zip)", command=self._ssh_backup_master_bundle).pack(side="left", padx=(0, 6))
        ttk.Button(row_remote_btn, text="กู้คืนลงบอร์ดใหม่ (.zip)", command=self._ssh_restore_master_bundle).pack(side="left", padx=(0, 6))
        ttk.Button(row_remote_btn, text="รีบูตบอร์ด", command=self._ssh_reboot_board).pack(side="left")

        log_card = ttk.Frame(self.tab_ssh, style="Card.TFrame", padding=10)
        log_card.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        ttk.Label(log_card, text="บันทึกการทำงานระยะไกล", style="Muted.TLabel").pack(anchor="w")
        self.txt_ssh_log = tk.Text(log_card, height=10, font=("Consolas", 9), bg="#0F172A", fg="#E2E8F0", relief="flat", padx=10, pady=8)
        self.txt_ssh_log.pack(fill="both", expand=True, pady=(4, 0))

    def _append_ssh_log(self, text: str) -> None:
        self.txt_ssh_log.insert("end", text + "\n")
        self.txt_ssh_log.see("end")

    def _scan_lan_hosts(self) -> None:
        hosts = core.scan_lan_arp_hosts()
        values = [h["ip"] for h in hosts]
        self.cmb_ssh_host["values"] = values
        if values and not self.var_ssh_host.get().strip():
            self.var_ssh_host.set(values[0])
        self._append_ssh_log(f"พบอุปกรณ์ในวง LAN จำนวน {len(hosts)} เครื่อง: {', '.join(values[:12])}")
        self.var_status_bar.set(f"สแกนวง LAN พบ {len(hosts)} เครื่อง")

    def _ssh_inspect(self) -> None:
        host = self.var_ssh_host.get().strip()
        user = self.var_ssh_user.get().strip() or "root"
        pwd = self.var_ssh_pass.get()
        if not host:
            messagebox.showwarning("แจ้งเตือน", "กรุณาระบุหรือสแกนเลือก IP บอร์ดลูกก่อน")
            return
        self.var_status_bar.set(f"กำลังตรวจสอบเครือข่ายบอร์ด {host} ผ่าน SSH...")

        def _worker() -> None:
            try:
                info = core.ssh_inspect_child_network(host, user, pwd)

                def _done() -> None:
                    ifaces = info.get("interfaces", {})
                    summary = ", ".join(f"{k}={v}" for k, v in ifaces.items()) or "-"
                    self.var_ssh_info.set(f"Hostname: {info.get('hostname')} | Interfaces: {summary} | Gateway: {info.get('gateway') or '-'}")
                    if ifaces:
                        self.cmb_static_iface["values"] = tuple(ifaces.keys())
                        def_if = info.get("default_iface") or next(iter(ifaces.keys()))
                        self.var_static_iface.set(def_if)
                        if def_if in ifaces:
                            self.var_static_cidr.set(ifaces[def_if])
                    if info.get("gateway"):
                        self.var_static_gw.set(info["gateway"])
                    self._append_ssh_log(f"[OK] {host} ({info.get('hostname')}): {summary} gw={info.get('gateway')}")
                    self.var_status_bar.set(f"ตรวจสอบบอร์ด {host} สำเร็จ")

                self.root.after(0, _done)
            except Exception as exc:
                msg = str(exc)
                self.root.after(0, lambda m=msg: (self._append_ssh_log(f"[ERR] {m}"), messagebox.showerror("SSH ผิดพลาด", m)))

        threading.Thread(target=_worker, daemon=True).start()

    def _ssh_apply_static_ip(self) -> None:
        host = self.var_ssh_host.get().strip()
        user = self.var_ssh_user.get().strip() or "root"
        pwd = self.var_ssh_pass.get()
        iface = self.var_static_iface.get().strip()
        cidr = self.var_static_cidr.get().strip()
        gw = self.var_static_gw.get().strip()
        dns = self.var_static_dns.get().strip()
        if not host or not cidr or not gw:
            messagebox.showwarning("แจ้งเตือน", "กรุณากรอก IP บอร์ด, Static IP/Prefix และ Gateway ให้ครบ")
            return
        if not messagebox.askyesno("ยืนยันการล็อก/เปลี่ยน IP", f"ต้องการตั้งค่า {iface} ของบอร์ด {host} เป็น {cidr} (GW: {gw}) หรือไม่?"):
            return
        self.var_status_bar.set(f"กำลังตั้งค่า Static IP {cidr} บน {host}...")

        def _worker() -> None:
            try:
                res = core.ssh_set_child_static_ip(host, user, pwd, iface, cidr, gw, dns)

                def _done() -> None:
                    self._append_ssh_log(f"[STATIC IP] ok={res['ok']} new_ip={res['new_ip']} out={res['stdout']} err={res['stderr']}")
                    if res["ok"]:
                        self.var_ssh_host.set(res["new_ip"])
                        messagebox.showinfo("สำเร็จ", f"ตั้งค่า Static IP เป็น {res['cidr']} เรียบร้อย (บอร์ดกำลังสลับไปที่ {res['new_ip']})")
                    else:
                        messagebox.showwarning("แจ้งเตือน", f"ไม่สามารถตั้งค่า Static IP ได้:\n{res['stdout']}\n{res['stderr']}")
                    self.var_status_bar.set("ตั้งค่า Static IP เสร็จสิ้น")

                self.root.after(0, _done)
            except Exception as exc:
                msg = str(exc)
                self.root.after(0, lambda m=msg: (self._append_ssh_log(f"[ERR] {m}"), messagebox.showerror("ผิดพลาด", m)))

        threading.Thread(target=_worker, daemon=True).start()

    def _ssh_auto_setup(self) -> None:
        host = self.var_ssh_host.get().strip()
        user = self.var_ssh_user.get().strip() or "root"
        pwd = self.var_ssh_pass.get()
        zone = self.var_zone_name.get().strip() or "Zone 1"
        master_host = self.var_master_host.get().strip() or core.get_local_lan_ip()
        token = self.var_node_token.get().strip()
        pin = self.var_gpio_pin.get().strip() or "PA20"
        mode = self.var_net_mode.get().strip() or "lan"
        ts_key = self.var_ts_authkey.get().strip()
        clean_old = bool(self.var_clean_old.get())
        if not host or not token:
            messagebox.showwarning("แจ้งเตือน", "กรุณาระบุ IP บอร์ดลูก และตรวจสอบว่ามี NODE_TOKEN ในแท็บเครื่องแม่แล้ว")
            return
        if not messagebox.askyesno("ยืนยัน SSH Auto-Setup", f"ติดตั้งบอร์ดลูก {host} เป็นโซน '{zone}' โหมด '{mode}' ชี้มาที่เครื่องแม่ {master_host}?"):
            return
        self.var_status_bar.set(f"กำลังติดตั้งบอร์ดลูก {host} ผ่าน SSH...")

        def _worker() -> None:
            try:
                res = core.ssh_auto_setup_child(
                    base_dir=self.base_dir,
                    host=host,
                    username=user,
                    password=pwd,
                    zone_name=zone,
                    master_host=master_host,
                    node_token=token,
                    gpio_pin=pin,
                    network_mode=mode,
                    ts_authkey=ts_key,
                    clean_old=clean_old,
                )

                def _done() -> None:
                    self._append_ssh_log(f"[AUTO-SETUP] ok={res['ok']} rc={res['returncode']}\n{res['stdout']}\n{res['stderr']}")
                    if res["ok"]:
                        self._refresh_nodes()
                        messagebox.showinfo("ติดตั้งสำเร็จ", f"ติดตั้งบอร์ดลูก '{zone}' ({host}) เสร็จเรียบร้อยแล้ว")
                    else:
                        messagebox.showerror("ติดตั้งไม่สำเร็จ", f"Exit {res['returncode']}\n{res['stderr'] or res['stdout']}")
                    self.var_status_bar.set("SSH Auto-Setup เสร็จสิ้น")

                self.root.after(0, _done)
            except Exception as exc:
                msg = str(exc)
                self.root.after(0, lambda m=msg: (self._append_ssh_log(f"[ERR] {m}"), messagebox.showerror("SSH ผิดพลาด", m)))

        threading.Thread(target=_worker, daemon=True).start()

    def _ssh_cleanup_board(self) -> None:
        host = self.var_ssh_host.get().strip()
        user = self.var_ssh_user.get().strip() or "root"
        pwd = self.var_ssh_pass.get()
        if not host:
            messagebox.showwarning("แจ้งเตือน", "กรุณาระบุ IP บอร์ดลูกก่อน")
            return
        if not messagebox.askyesno("ยืนยันการล้างไฟล์เก่า", f"หยุดเซอร์วิสและลบไฟล์ระบบ PTC SmartVoice เก่าทั้งหมดบนบอร์ด {host} หรือไม่?"):
            return
        self.var_status_bar.set(f"กำลังล้างไฟล์เก่าบนบอร์ด {host}...")

        def _worker() -> None:
            try:
                res = core.ssh_cleanup_child(host=host, username=user, password=pwd)

                def _done() -> None:
                    self._append_ssh_log(f"[SSH-CLEAN] ok={res['ok']} rc={res['returncode']}\n{res['stdout']}\n{res['stderr']}")
                    if res["ok"]:
                        self._refresh_nodes()
                        messagebox.showinfo("ล้างไฟล์เก่าสำเร็จ", f"หยุดเซอร์วิสและลบไฟล์เก่าบนบอร์ด {host} เรียบร้อยแล้ว")
                    else:
                        messagebox.showerror("ล้างไฟล์เก่าไม่สำเร็จ", f"Exit {res['returncode']}\n{res['stderr'] or res['stdout']}")
                    self.var_status_bar.set("ล้างไฟล์เก่าบนบอร์ดเสร็จสิ้น")

                self.root.after(0, _done)
            except Exception as exc:
                msg = str(exc)
                self.root.after(0, lambda m=msg: (self._append_ssh_log(f"[ERR] {m}"), messagebox.showerror("SSH ผิดพลาด", m)))

        threading.Thread(target=_worker, daemon=True).start()

    def _ssh_configure_wifi_always_on(self) -> None:
        host = self.var_ssh_host.get().strip()
        user = self.var_ssh_user.get().strip() or "root"
        pwd = self.var_ssh_pass.get()
        ssid = self.var_wifi_ssid.get().strip()
        wifi_pwd = self.var_wifi_pass.get()
        iface = self.var_static_iface.get().strip() or "wlan0"
        if not host or not ssid:
            messagebox.showwarning("แจ้งเตือน", "กรุณาระบุ IP บอร์ดและชื่อ Wi-Fi (SSID) ให้ครบ")
            return
        if not messagebox.askyesno("ยืนยันตั้งค่า Wi-Fi ถาวร", f"ตั้งค่าจำ Wi-Fi '{ssid}' + ปิด Power Save + ติดตั้ง Watchdog 30 วิ บนบอร์ด {host} ({iface}) หรือไม่?"):
            return
        self.var_status_bar.set(f"กำลังตั้งค่า Always-On Wi-Fi บน {host}...")

        def _worker() -> None:
            try:
                res = core.ssh_configure_wifi_always_on(
                    host=host,
                    username=user,
                    password=pwd,
                    ssid=ssid,
                    wifi_password=wifi_pwd,
                    iface=iface,
                )

                def _done() -> None:
                    self._append_ssh_log(f"[WIFI-ALWAYS-ON] ok={res['ok']} rc={res['returncode']}\n{res['stdout']}\n{res['stderr']}")
                    if res["ok"]:
                        messagebox.showinfo("สำเร็จ", f"ตั้งค่า Wi-Fi จำถาวร '{ssid}' + Watchdog 30 วิ บนบอร์ด {host} เรียบร้อยแล้ว")
                    else:
                        messagebox.showerror("ตั้งค่าไม่สำเร็จ", f"Exit {res['returncode']}\n{res['stderr'] or res['stdout']}")
                    self.var_status_bar.set("ตั้งค่า Always-On Wi-Fi เสร็จสิ้น")

                self.root.after(0, _done)
            except Exception as exc:
                msg = str(exc)
                self.root.after(0, lambda m=msg: (self._append_ssh_log(f"[ERR] {m}"), messagebox.showerror("SSH ผิดพลาด", m)))

        threading.Thread(target=_worker, daemon=True).start()

    def _ssh_setup_master_lite(self) -> None:
        host = self.var_ssh_host.get().strip()
        user = self.var_ssh_user.get().strip() or "root"
        pwd = self.var_ssh_pass.get()
        token = self.var_node_token.get().strip() or core.generate_secret(24)
        self.var_node_token.set(token)
        ssid = self.var_wifi_ssid.get().strip()
        wifi_pwd = self.var_wifi_pass.get()
        ts_key = self.var_ts_authkey.get().strip()
        ts_host = self.var_lite_ts_hostname.get().strip() or "ptc-master-lite"
        if not host:
            messagebox.showwarning("แจ้งเตือน", "กรุณาระบุ IP ของ Orange Pi Lite ก่อน")
            return
        if not messagebox.askyesno("ยืนยันติดตั้ง Master Lite", f"ติดตั้ง Orange Pi Lite ({host}) เป็นเครื่องแม่แบบเบา (ZRAM 256MB + Dispatch-Only + Auto-Boot + Tailscale Funnel)?"):
            return
        self.var_status_bar.set(f"กำลังติดตั้ง Master Lite บน {host}...")

        def _worker() -> None:
            try:
                res = core.ssh_setup_master_orangepi_lite(
                    base_dir=self.base_dir,
                    host=host,
                    username=user,
                    password=pwd,
                    node_token=token,
                    wifi_ssid=ssid,
                    wifi_password=wifi_pwd,
                    ts_authkey=ts_key,
                    ts_hostname=ts_host,
                )

                def _done() -> None:
                    self._append_ssh_log(f"[MASTER-LITE] ok={res['ok']} rc={res['returncode']} funnel={res.get('funnel_url') or '-'}\n{res['stdout']}\n{res['stderr']}")
                    if res["ok"]:
                        extra = f"\nFunnel URL: {res['funnel_url']}" if res.get("funnel_url") else ""
                        messagebox.showinfo("ติดตั้ง Master Lite สำเร็จ", f"ติดตั้ง Orange Pi Lite ({host}) เรียบร้อยแล้ว{extra}")
                    else:
                        messagebox.showerror("ติดตั้งไม่สำเร็จ", f"Exit {res['returncode']}\n{res['stderr'] or res['stdout']}")
                    self.var_status_bar.set("ติดตั้ง Master Lite เสร็จสิ้น")

                self.root.after(0, _done)
            except Exception as exc:
                msg = str(exc)
                self.root.after(0, lambda m=msg: (self._append_ssh_log(f"[ERR] {m}"), messagebox.showerror("SSH ผิดพลาด", m)))

        threading.Thread(target=_worker, daemon=True).start()

    def _ssh_check_master_health(self) -> None:
        host = self.var_ssh_host.get().strip()
        user = self.var_ssh_user.get().strip() or "root"
        pwd = self.var_ssh_pass.get()
        if not host:
            messagebox.showwarning("แจ้งเตือน", "กรุณาระบุ IP บอร์ดก่อน")
            return
        self.var_status_bar.set(f"กำลังตรวจสถานะบอร์ด {host}...")

        def _worker() -> None:
            try:
                res = core.ssh_check_master_health(host, user, pwd)

                def _done() -> None:
                    svcs = res.get("services", {})
                    summary = (
                        f"[HEALTH] {host} | Master={svcs.get('master')} | Tailscale={svcs.get('tailscaled')} | "
                        f"Watchdog={svcs.get('wifi_watchdog')} | ZRAM={svcs.get('zram')} | "
                        f"RAM ว่าง={res.get('ram_avail_mb')}MB | ZRAM ว่าง={res.get('zram_free_mb')}MB | "
                        f"Funnel={res.get('funnel_url') or '-'}"
                    )
                    self._append_ssh_log(summary)
                    self.var_status_bar.set(f"ตรวจสถานะ {host} เสร็จสิ้น ({'OK' if res['ok'] else 'CHECK'})")

                self.root.after(0, _done)
            except Exception as exc:
                msg = str(exc)
                self.root.after(0, lambda m=msg: (self._append_ssh_log(f"[ERR] {m}"), messagebox.showerror("SSH ผิดพลาด", m)))

        threading.Thread(target=_worker, daemon=True).start()

    def _ssh_enable_tailscale_funnel(self) -> None:
        host = self.var_ssh_host.get().strip()
        user = self.var_ssh_user.get().strip() or "root"
        pwd = self.var_ssh_pass.get()
        ts_host = self.var_lite_ts_hostname.get().strip() or "ptc-master"
        ts_key = self.var_ts_authkey.get().strip()
        if not host:
            messagebox.showwarning("แจ้งเตือน", "กรุณาระบุ IP บอร์ดก่อน")
            return
        self.var_status_bar.set(f"กำลังเปิด Tailscale Funnel ({ts_host}) บน {host}...")

        def _worker() -> None:
            try:
                res = core.ssh_enable_tailscale_funnel(host, user, pwd, hostname=ts_host, ts_authkey=ts_key)

                def _done() -> None:
                    self._append_ssh_log(f"[TAILSCALE] funnel={res.get('funnel_url') or '-'} auth={res.get('auth_url') or '-'}")
                    if res.get("auth_url"):
                        if messagebox.askyesno("ต้องล็อกอิน Tailscale", f"เปิดลิงก์ยืนยันบนเบราว์เซอร์เลยไหม?\n{res['auth_url']}"):
                            webbrowser.open(res["auth_url"])
                    elif res.get("funnel_url"):
                        messagebox.showinfo("Tailscale Funnel พร้อมแล้ว", f"URL เครื่องแม่:\n{res['funnel_url']}")
                    else:
                        messagebox.showwarning("แจ้งเตือน", f"ยังไม่พบ Funnel URL\n{res.get('stdout', '')}")
                    self.var_status_bar.set("ตั้งค่า Tailscale เสร็จสิ้น")

                self.root.after(0, _done)
            except Exception as exc:
                msg = str(exc)
                self.root.after(0, lambda m=msg: (self._append_ssh_log(f"[ERR] {m}"), messagebox.showerror("SSH ผิดพลาด", m)))

        threading.Thread(target=_worker, daemon=True).start()

    def _ssh_backup_master_bundle(self) -> None:
        host = self.var_ssh_host.get().strip()
        user = self.var_ssh_user.get().strip() or "root"
        pwd = self.var_ssh_pass.get()
        if not host:
            messagebox.showwarning("แจ้งเตือน", "กรุณาระบุ IP บอร์ดก่อน")
            return
        save_path = filedialog.asksaveasfilename(
            title="บันทึกไฟล์ Backup บอร์ดเครื่องแม่ (.zip)",
            defaultextension=".zip",
            initialfile="ptc_master_board_backup.zip",
            filetypes=[("ZIP Archive", "*.zip")],
        )
        if not save_path:
            return
        self.var_status_bar.set(f"กำลังสำรองข้อมูล WAL-Safe จาก {host}...")

        def _worker() -> None:
            try:
                res = core.ssh_backup_master_bundle(host, user, pwd, save_path)

                def _done() -> None:
                    self._append_ssh_log(f"[BACKUP] ok={res['ok']} -> {save_path}")
                    if res["ok"]:
                        messagebox.showinfo("สำรองข้อมูลสำเร็จ", f"บันทึกไฟล์ย้ายบอร์ดไว้ที่:\n{save_path}")
                    else:
                        messagebox.showerror("สำรองข้อมูลไม่สำเร็จ", res.get("stderr") or res.get("stdout") or "Unknown error")
                    self.var_status_bar.set("สำรองข้อมูลเสร็จสิ้น")

                self.root.after(0, _done)
            except Exception as exc:
                msg = str(exc)
                self.root.after(0, lambda m=msg: (self._append_ssh_log(f"[ERR] {m}"), messagebox.showerror("SSH ผิดพลาด", m)))

        threading.Thread(target=_worker, daemon=True).start()

    def _ssh_restore_master_bundle(self) -> None:
        host = self.var_ssh_host.get().strip()
        user = self.var_ssh_user.get().strip() or "root"
        pwd = self.var_ssh_pass.get()
        if not host:
            messagebox.showwarning("แจ้งเตือน", "กรุณาระบุ IP บอร์ดก่อน")
            return
        zip_path = filedialog.askopenfilename(
            title="เลือกไฟล์ Backup (.zip) เพื่อกู้คืนลงบอร์ดใหม่",
            filetypes=[("ZIP Archive", "*.zip")],
        )
        if not zip_path:
            return
        if not messagebox.askyesno("ยืนยันกู้คืนข้อมูล", f"กู้คืน .env + ฐานข้อมูล + เสียงพรีเซ็ต ลงบอร์ด {host} และรีสตาร์ตระบบ?"):
            return
        self.var_status_bar.set(f"กำลังกู้คืนข้อมูลลง {host}...")

        def _worker() -> None:
            try:
                res = core.ssh_restore_master_bundle(host, user, pwd, zip_path)

                def _done() -> None:
                    self._append_ssh_log(f"[RESTORE] ok={res['ok']} <- {zip_path}")
                    if res["ok"]:
                        messagebox.showinfo("กู้คืนสำเร็จ", f"ย้ายข้อมูลลงบอร์ด {host} และเริ่มระบบใหม่เรียบร้อยแล้ว")
                    else:
                        messagebox.showerror("กู้คืนไม่สำเร็จ", res.get("stderr") or res.get("stdout") or "Unknown error")
                    self.var_status_bar.set("กู้คืนข้อมูลเสร็จสิ้น")

                self.root.after(0, _done)
            except Exception as exc:
                msg = str(exc)
                self.root.after(0, lambda m=msg: (self._append_ssh_log(f"[ERR] {m}"), messagebox.showerror("SSH ผิดพลาด", m)))

        threading.Thread(target=_worker, daemon=True).start()

    def _ssh_reboot_board(self) -> None:
        host = self.var_ssh_host.get().strip()
        user = self.var_ssh_user.get().strip() or "root"
        pwd = self.var_ssh_pass.get()
        if not host:
            messagebox.showwarning("แจ้งเตือน", "กรุณาระบุ IP บอร์ดก่อน")
            return
        if not messagebox.askyesno("ยืนยันรีบูตบอร์ด", f"สั่งรีบูตบอร์ด {host} ตอนนี้เลยไหม?"):
            return

        def _worker() -> None:
            try:
                res = core.ssh_reboot_board(host, user, pwd)
                self.root.after(0, lambda: self._append_ssh_log(f"[REBOOT] {host} ok={res['ok']} (รอ ~30-40 วิ แล้วกดเช็กสถานะ)"))
            except Exception as exc:
                msg = str(exc)
                self.root.after(0, lambda m=msg: (self._append_ssh_log(f"[ERR] {m}"), messagebox.showerror("SSH ผิดพลาด", m)))

        threading.Thread(target=_worker, daemon=True).start()

    def _build_migrate_tab(self) -> None:
        card = ttk.Frame(self.tab_migrate, style="Card.TFrame", padding=16)
        card.pack(fill="x", padx=8, pady=8)
        ttk.Label(card, text="สำรองข้อมูลเพื่อย้ายเครื่องแม่ (.zip)", style="Section.TLabel").pack(anchor="w", pady=(0, 8))
        self.var_inc_cache = tk.BooleanVar(value=False)
        ttk.Checkbutton(card, text="รวมไฟล์แคชเสียง (local_data/audio_cache)", variable=self.var_inc_cache).pack(anchor="w", pady=4)
        row1 = ttk.Frame(card, style="Card.TFrame")
        row1.pack(fill="x", pady=6)
        ttk.Button(row1, text="สำรองข้อมูลเครื่องแม่ (.zip)", style="Primary.TButton", command=self._export_backup).pack(side="left", padx=(0, 8))
        ttk.Button(row1, text="กู้คืนข้อมูลบนเครื่องแม่ใหม่ (.zip)", style="Action.TButton", command=self._import_backup).pack(side="left")

        danger = ttk.Frame(self.tab_migrate, style="Card.TFrame", padding=16)
        danger.pack(fill="x", padx=8, pady=8)
        ttk.Label(danger, text="ยกเลิก / ถอนการติดตั้งเครื่องแม่เก่า", style="Section.TLabel").pack(anchor="w", pady=(0, 8))
        self.var_rm_env = tk.BooleanVar(value=False)
        ttk.Checkbutton(danger, text="ลบไฟล์ .env ออกด้วย", variable=self.var_rm_env).pack(anchor="w", pady=4)
        ttk.Button(danger, text="ถอนการติดตั้งเครื่องแม่ (หยุดเซิร์ฟเวอร์ + ปิด Funnel + ลบ Auto-Start)", style="Action.TButton", command=self._uninstall_master).pack(anchor="w", pady=8)

    def _copy(self, text: str) -> None:
        if not text:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.var_status_bar.set("คัดลอกลงคลิปบอร์ดแล้ว")

    def _toggle_password_visibility(self) -> None:
        showing = not self.var_show_pass.get()
        self.var_show_pass.set(showing)
        self.ent_admin_pass.configure(show="" if showing else "*")
        self.btn_toggle_pass.configure(text="ซ่อน" if showing else "แสดง")

    def _schedule_live_board_poll(self) -> None:
        self._refresh_nodes()
        self.root.after(5000, self._schedule_live_board_poll)

    def _load_initial_state(self) -> None:
        env = core.read_env_file(self.env_path)
        self.var_ts_hostname.set(env.get("TAILSCALE_HOSTNAME", "ptc-phrae"))
        self.var_admin_user.set(env.get("ADMIN_USERNAME", "admin"))
        self.var_admin_pass.set(env.get("ADMIN_PASSWORD", ""))
        self.var_api_key.set(env.get("PA_API_KEY", ""))
        self.var_node_token.set(env.get("NODE_TOKEN", ""))
        self._refresh_status()
        self._generate_child_cmd()

    def _refresh_status(self) -> None:
        running = core.is_master_server_running()
        self.var_server_badge.set("Master: RUNNING" if running else "Master: STOPPED")
        self.var_lan_ip.set(core.get_local_lan_ip())
        ts = core.get_tailscale_status()
        self.var_ts_badge.set("Tailscale: ONLINE" if ts.get("online") else "Tailscale: OFFLINE")
        self.var_ts_ip.set(ts.get("ip") or "-")
        self.var_funnel_url.set(ts.get("funnel_url") or "-")
        self._refresh_nodes()

    def _save_master_and_funnel(self) -> None:
        env = core.read_env_file(self.env_path)
        env["NODE_ROLE"] = "master"
        env["TAILSCALE_HOSTNAME"] = self.var_ts_hostname.get().strip() or "ptc-phrae"
        env["RELAY_GPIO_PIN"] = env.get("RELAY_GPIO_PIN") or "PA20"
        env["ADMIN_USERNAME"] = self.var_admin_user.get().strip() or "admin"
        env["ADMIN_PASSWORD"] = self.var_admin_pass.get().strip() or ("Ptc-" + core.generate_secret(6))
        env["PA_API_KEY"] = self.var_api_key.get().strip() or core.generate_secret(24)
        env["NODE_TOKEN"] = self.var_node_token.get().strip() or core.generate_secret(24)
        env["SESSION_SECRET"] = env.get("SESSION_SECRET") or core.generate_secret(32)
        core.write_env_file(self.env_path, env)
        self.var_admin_pass.set(env["ADMIN_PASSWORD"])
        self.var_api_key.set(env["PA_API_KEY"])
        self.var_node_token.set(env["NODE_TOKEN"])
        try:
            core.set_tailscale_hostname(env["TAILSCALE_HOSTNAME"])
        except ValueError:
            core.enable_tailscale_funnel(8000)
        self._refresh_status()
        self._generate_child_cmd()
        self.var_status_bar.set(f"บันทึก .env และเปิด Funnel ({env['TAILSCALE_HOSTNAME']}) เรียบร้อย")
        messagebox.showinfo("สำเร็จ", f"บันทึกไฟล์ .env และตั้งชื่อลิงก์ '{env['TAILSCALE_HOSTNAME']}' เรียบร้อยแล้ว")

    def _start_server(self) -> None:
        core.start_master_server_process(self.base_dir)
        self.root.after(1000, self._refresh_status)
        self.var_status_bar.set("กำลังเปิด Master Server...")

    def _stop_server(self) -> None:
        core.stop_master_server_process()
        self._refresh_status()
        self.var_status_bar.set("หยุด Master Server แล้ว")

    def _open_public_web(self) -> None:
        url = self.var_funnel_url.get().strip()
        if url and url != "-":
            webbrowser.open(url)
        else:
            webbrowser.open("http://127.0.0.1:8000")

    def _apply_tailscale_hostname(self) -> None:
        name = self.var_ts_hostname.get().strip()
        try:
            res = core.set_tailscale_hostname(name)
        except ValueError as exc:
            messagebox.showwarning("แจ้งเตือน", str(exc))
            return
        if res.get("ok"):
            self._refresh_status()
            messagebox.showinfo("สำเร็จ", f"เปลี่ยนชื่อเครื่อง Tailscale เป็น '{name}' แล้ว\nลิงก์ใหม่: {self.var_funnel_url.get()}")
        else:
            messagebox.showwarning("แจ้งเตือน", f"เปลี่ยนชื่อไม่สำเร็จ:\n{res.get('stderr') or res.get('stdout')}")

    def _open_firewall(self) -> None:
        res = core.ensure_windows_firewall_port(8000)
        if res.get("ok"):
            messagebox.showinfo("สำเร็จ", "เปิด Windows Firewall พอร์ต TCP 8000 เรียบร้อยแล้ว")
        else:
            messagebox.showwarning("แจ้งเตือน", f"ต้องเปิดแบบ Run as Administrator:\n{res.get('stderr') or res.get('stdout')}")

    def _install_tailscale(self) -> None:
        self.var_status_bar.set("กำลังดาวน์โหลดและติดตั้ง Tailscale (กรุณากด Yes เมื่อหน้าต่าง UAC เด้งขึ้น)...")

        def _worker() -> None:
            res = core.install_tailscale_windows()
            self.root.after(
                0,
                lambda: (
                    self._refresh_status(),
                    self.var_status_bar.set("ติดตั้ง Tailscale เสร็จสิ้น" if res.get("ok") else "ติดตั้ง Tailscale ไม่สำเร็จ"),
                    messagebox.showinfo("Tailscale", "ติดตั้ง Tailscale สำเร็จ กรุณาล็อกอินด้วยบัญชี Google ในหน้าต่าง Tailscale")
                    if res.get("ok")
                    else messagebox.showwarning("แจ้งเตือน", f"ติดตั้งไม่สำเร็จ:\n{res.get('stderr') or res.get('stdout')}"),
                ),
            )

        threading.Thread(target=_worker, daemon=True).start()

    def _enable_autostart(self) -> None:
        res = core.register_windows_autostart(self.base_dir)
        if res.get("ok"):
            messagebox.showinfo("สำเร็จ", "ลงทะเบียน Auto-Start Windows เรียบร้อยแล้ว")
        else:
            messagebox.showwarning("แจ้งเตือน", f"ไม่สามารถลงทะเบียนได้ (อาจต้องเปิดแบบ Run as Administrator):\n{res.get('stderr', '')}")

    def _create_shortcut(self) -> None:
        res = core.create_desktop_shortcut(self.base_dir)
        if res.get("ok"):
            messagebox.showinfo("สำเร็จ", f"สร้างไอคอนบนหน้าจอ Desktop แล้ว:\n{res['shortcut_path']}")
        else:
            messagebox.showwarning("แจ้งเตือน", f"สร้าง Shortcut ไม่สำเร็จ:\n{res.get('result', {}).get('stderr', '')}")

    def _on_mode_change(self) -> None:
        mode = self.var_net_mode.get()
        if mode == "lan":
            self.var_master_host.set(self.var_lan_ip.get())
        elif mode == "tailscale":
            ts_ip = self.var_ts_ip.get()
            self.var_master_host.set(ts_ip if ts_ip and ts_ip != "-" else "100.x.x.x")
        else:
            funnel = self.var_funnel_url.get()
            self.var_master_host.set(funnel if funnel and funnel != "-" else "https://master-pc.tailxxxx.ts.net")
        self._generate_child_cmd()

    def _generate_child_cmd(self) -> None:
        cmd = core.build_child_install_command(
            zone_name=self.var_zone_name.get() or "Zone 1",
            master_host=self.var_master_host.get() or core.get_local_lan_ip(),
            node_token=self.var_node_token.get(),
            gpio_pin=self.var_gpio_pin.get() or "PA20",
            ts_authkey=self.var_ts_authkey.get(),
            network_mode=self.var_net_mode.get(),
        )
        self.var_child_cmd.set(cmd)

    def _refresh_nodes(self) -> None:
        for item in self.tree_nodes.get_children():
            self.tree_nodes.delete(item)
        try:
            raw_nodes = core.fetch_nodes(api_key=self.var_api_key.get().strip())
        except Exception:
            raw_nodes = []
        nodes = [n for n in raw_nodes if str(n.get("ip") or "").strip().lower() != "testclient"]
        online_count = 0
        for n in nodes:
            is_on = bool(n.get("online"))
            if is_on:
                online_count += 1
            raw_state = str(n.get("state") or "STANDBY").upper()
            activity = (
                "ปิดอยู่"
                if not is_on
                else "กำลังออกอากาศ"
                if raw_state == "PLAYING"
                else "กำลังอุ่นเครื่อง"
                if raw_state == "PREWARM"
                else "พร้อมใช้งาน"
            )
            relay_lbl = "เปิด (ON)" if n.get("relay_state") else "ปิด (OFF)"
            vol_val = int(n.get("volume")) if n.get("volume") is not None else 80
            self.tree_nodes.insert(
                "",
                "end",
                iid=str(n.get("node_id")),
                tags=("online" if is_on else "offline",),
                values=(
                    n.get("node_id", ""),
                    n.get("name", ""),
                    "ออนไลน์" if is_on else "ออฟไลน์",
                    activity,
                    relay_lbl,
                    f"{vol_val}%",
                    n.get("ip", ""),
                    "เปิด" if n.get("enabled", 1) else "ปิด",
                    n.get("cpu_temp") if n.get("cpu_temp") is not None else "-",
                ),
            )
        offline_count = max(0, len(nodes) - online_count)
        if hasattr(self, "var_nodes_summary"):
            self.var_nodes_summary.set(f"รายการบอร์ดลูก: กำลังทำงาน {online_count} เครื่อง | ปิดอยู่ {offline_count} เครื่อง")

    def _selected_node_id(self) -> str | None:
        sel = self.tree_nodes.selection()
        return str(sel[0]) if sel else None

    def _toggle_selected_node(self) -> None:
        nid = self._selected_node_id()
        if not nid:
            return
        vals = self.tree_nodes.item(nid, "values")
        currently_enabled = vals[7] == "เปิด"
        try:
            core.toggle_node(nid, not currently_enabled, api_key=self.var_api_key.get().strip())
            self._refresh_nodes()
        except Exception as exc:
            messagebox.showerror("ผิดพลาด", str(exc))

    def _relay_selected_node(self, state: int) -> None:
        nid = self._selected_node_id()
        if not nid:
            return
        try:
            core.control_node_relay(nid, state, api_key=self.var_api_key.get().strip())
            self.var_status_bar.set(f"ส่งคำสั่งรีเลย์ {nid} -> {state}")
            self.root.after(400, self._refresh_nodes)
        except Exception as exc:
            messagebox.showerror("ผิดพลาด", str(exc))

    def _adjust_selected_node_volume(self, delta: int) -> None:
        nid = self._selected_node_id()
        if not nid:
            return
        vals = self.tree_nodes.item(nid, "values")
        cur = int(str(vals[5]).replace("%", "").strip() or "80")
        new_vol = max(0, min(100, cur + delta))
        try:
            core.control_node_volume(nid, new_vol, api_key=self.var_api_key.get().strip())
            self.var_status_bar.set(f"ปรับเสียงบอร์ด {nid} -> {new_vol}%")
            self.root.after(400, self._refresh_nodes)
        except Exception as exc:
            messagebox.showerror("ผิดพลาด", str(exc))

    def _delete_selected_node(self) -> None:
        nid = self._selected_node_id()
        if not nid:
            return
        if not messagebox.askyesno("ยืนยันการลบ", f"ต้องการลบบอร์ดลูก '{nid}' ออกจากระบบหรือไม่?"):
            return
        try:
            core.delete_node(nid, api_key=self.var_api_key.get().strip())
            self._refresh_nodes()
        except Exception as exc:
            messagebox.showerror("ผิดพลาด", str(exc))

    def _export_backup(self) -> None:
        dest = filedialog.asksaveasfilename(
            title="บันทึกไฟล์สำรองข้อมูลเครื่องแม่",
            defaultextension=".zip",
            initialfile="PTC_SmartVoice_Master_Backup.zip",
            filetypes=[("ZIP Archive", "*.zip")],
        )
        if not dest:
            return
        res = core.export_migration_bundle(self.base_dir, dest, include_audio_cache=self.var_inc_cache.get())
        messagebox.showinfo("สำรองข้อมูลสำเร็จ", f"บันทึกแล้ว {res['files_count']} ไฟล์ที่:\n{res['zip_path']}")

    def _import_backup(self) -> None:
        src = filedialog.askopenfilename(title="เลือกไฟล์สำรอง (.zip)", filetypes=[("ZIP Archive", "*.zip")])
        if not src:
            return
        try:
            res = core.import_migration_bundle(self.base_dir, src)
            self._load_initial_state()
            messagebox.showinfo("กู้คืนสำเร็จ", f"กู้คืนไฟล์แล้ว {res['files_count']} ไฟล์")
        except Exception as exc:
            messagebox.showerror("กู้คืนไม่สำเร็จ", str(exc))

    def _uninstall_master(self) -> None:
        if not messagebox.askyesno("ยืนยันการถอนการติดตั้ง", "ต้องการหยุดเซิร์ฟเวอร์ ปิด Tailscale Funnel และลบ Auto-Start ออกจากเครื่องนี้หรือไม่?"):
            return
        core.stop_master_server_process()
        res = core.uninstall_master_setup(self.base_dir, remove_env=self.var_rm_env.get())
        self._refresh_status()
        messagebox.showinfo("ดำเนินการเรียบร้อย", f"ถอนการติดตั้งเสร็จสิ้น (ลบ .env: {res['env_removed']})")


def launch_desktop_setup(base_dir: Path = ROOT_DIR) -> None:
    root = tk.Tk()
    SmartVoiceDesktopSetupApp(root, base_dir=base_dir)
    root.mainloop()


if __name__ == "__main__":
    launch_desktop_setup()

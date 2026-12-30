use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::HashMap;
use std::net::{IpAddr, Ipv4Addr, SocketAddr, UdpSocket};
use std::path::PathBuf;
use std::process::Stdio;
use std::sync::{Arc, OnceLock};
use std::time::{Duration, SystemTime};
use tauri::{AppHandle, Emitter, Manager, State};
use tokio::io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader};
use tokio::net::TcpStream;
use tokio::process::Command;
use tokio::sync::Mutex;

#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

const PROTECTED_BOARD_IPS: &[&str] = &["192.168.100.254"];

const MUTATING_OPS: &[&str] = &[
    "ssh_set_static_ip",
    "ssh_configure_wifi_always_on",
    "ssh_delete_saved_wifi",
    "ssh_setup_master_lite",
    "ssh_enable_tailscale_funnel",
    "ssh_poll_tailscale_and_funnel",
    "ssh_install_tailscale",
    "ssh_diagnose_and_heal",
    "ssh_fast_sync_master",
    "ssh_backup_master_bundle",
    "ssh_restore_master_bundle",
    "ssh_reboot_board",
    "ssh_cleanup_child",
    "ssh_auto_setup_child",
    "toggle_node",
    "control_node_relay",
    "control_node_volume",
    "rename_node",
    "delete_node",
    "node_config",
    "node_action",
    "batch_repoint_nodes",
    "storage_delete_file",
    "storage_prune_cache",
    "storage_toggle_lock",
    "master_emergency_stop",
    "esp32_update_config",
    "esp32_direct_config",
    "esp32_flash_usb",
    "esp32_provision_usb",
    "esp32_set_wifi_mode",
    "esp32_ota_update",
    "esp32_ota_fleet_update",
];

const TARGET_HOST_KEYS: &[&str] = &[
    "host",
    "ip",
    "static_ip",
    "static_ip_cidr",
    "target_host",
    "dest_host",
    "master_host",
    "master_url",
    "base_url",
];

#[derive(Default)]
struct TaskManager {
    active_pids: Arc<Mutex<HashMap<String, u32>>>,
    active_exclusive_ops: Arc<Mutex<HashMap<String, String>>>,
    code_editor: Mutex<Option<CodeEditor>>,
}

/// The local code page. It ends when its stdin closes, so it never outlives PTC Voice.
struct CodeEditor {
    child: tokio::process::Child,
    _stdin: Option<tokio::process::ChildStdin>,
    url: String,
}

fn exclusive_lock_key(op: &str) -> Option<&'static str> {
    match op.trim() {
        "esp32_flash_usb" | "esp32_provision_usb" => Some("esp32_usb_flash"),
        "esp32_ota_update" | "esp32_ota_fleet_update" => Some("esp32_ota_exclusive"),
        "ssh_setup_master_lite"
        | "ssh_fast_sync_master"
        | "ssh_backup_master"
        | "ssh_backup_master_bundle"
        | "ssh_restore_master"
        | "ssh_restore_master_bundle"
        | "ssh_configure_wifi_always_on"
        | "ssh_set_static_ip"
        | "ssh_auto_setup_child"
        | "ssh_cleanup_child"
        | "ssh_install_tailscale"
        | "ssh_enable_tailscale_funnel"
        | "ssh_diagnose_and_heal" => Some("ssh_exclusive"),
        "win_install_tailscale" => Some("win_install"),
        _ => None,
    }
}

struct ExclusiveSlotGuard {
    map: Arc<Mutex<HashMap<String, String>>>,
    key: String,
    job_id: String,
}

impl Drop for ExclusiveSlotGuard {
    fn drop(&mut self) {
        if let Ok(mut guard) = self.map.try_lock() {
            if guard.get(&self.key).map(|v| v == &self.job_id).unwrap_or(false) {
                guard.remove(&self.key);
            }
            return;
        }
        let map = self.map.clone();
        let key = self.key.clone();
        let job_id = self.job_id.clone();
        tokio::spawn(async move {
            let mut guard = map.lock().await;
            if guard.get(&key).map(|v| v == &job_id).unwrap_or(false) {
                guard.remove(&key);
            }
        });
    }
}

async fn try_acquire_exclusive_slot(
    state: &TaskManager,
    op: &str,
    job_id: &str,
) -> Result<Option<ExclusiveSlotGuard>, String> {
    let Some(lock_key) = exclusive_lock_key(op) else {
        return Ok(None);
    };
    let mut guard = state.active_exclusive_ops.lock().await;
    if guard.contains_key(lock_key) {
        return Err(
            "มีงานประเภทเดียวกันกำลังทำงานอยู่แล้ว กรุณารอให้งานเดิมเสร็จสิ้นหรือกดยกเลิกงานก่อน"
                .to_string(),
        );
    }
    guard.insert(lock_key.to_string(), job_id.to_string());
    Ok(Some(ExclusiveSlotGuard {
        map: state.active_exclusive_ops.clone(),
        key: lock_key.to_string(),
        job_id: job_id.to_string(),
    }))
}

#[derive(Serialize, Deserialize, Clone)]
struct LanBoardInfo {
    ip: String,
    ssh_open: bool,
    esp32_open: bool,
    master_api_open: bool,
    protected: bool,
    role: String,
    label: String,
}

#[derive(Serialize, Deserialize, Clone)]
struct EnvCheckInfo {
    has_repo: bool,
    has_python: bool,
    python_cmd: String,
    local_lan_ip: String,
    standalone_mode: bool,
}

fn resolve_repo_root() -> Result<PathBuf, String> {
    let mut candidates: Vec<PathBuf> = Vec::new();
    if let Ok(cwd) = std::env::current_dir() {
        candidates.push(cwd.clone());
        let mut p = cwd.as_path();
        for _ in 0..5 {
            if let Some(parent) = p.parent() {
                candidates.push(parent.to_path_buf());
                p = parent;
            }
        }
    }
    if let Ok(exe) = std::env::current_exe() {
        let mut p = exe.as_path();
        for _ in 0..6 {
            if let Some(parent) = p.parent() {
                candidates.push(parent.to_path_buf());
                p = parent;
            }
        }
    }
    for dir in candidates {
        if dir.join("tools").join("pa_bridge_worker.py").is_file() {
            return Ok(dir);
        }
    }
    Err("โหมดใช้งานเดี่ยว: ไม่พบโฟลเดอร์เครื่องมือติดตั้ง (tools/pa_bridge_worker.py) — สามารถคุมบอร์ดผ่านวงแลนได้ทันที แต่หากต้องการติดตั้ง SSH หรือแฟลชสาย USB กรุณาวางโปรแกรมในโฟลเดอร์ชุดติดตั้ง".to_string())
}

static PYTHON_CMD_CACHE: tokio::sync::OnceCell<Option<String>> = tokio::sync::OnceCell::const_new();

async fn resolve_python_command() -> Option<String> {
    PYTHON_CMD_CACHE
        .get_or_init(|| async {
            for candidate in ["python", "py", "python3"] {
                let mut cmd = Command::new(candidate);
                cmd.arg("--version")
                    .stdout(Stdio::null())
                    .stderr(Stdio::null());
                #[cfg(windows)]
                cmd.creation_flags(CREATE_NO_WINDOW);
                if let Ok(Ok(status)) = tokio::time::timeout(Duration::from_secs(2), cmd.status()).await {
                    if status.success() {
                        return Some(candidate.to_string());
                    }
                }
            }
            None
        })
        .await
        .clone()
}

fn is_tailscale_cgnat(ip: Ipv4Addr) -> bool {
    let o = ip.octets();
    o[0] == 100 && (o[1] & 0xC0) == 64
}

fn is_private_lan_ipv4(ip: Ipv4Addr) -> bool {
    ip.is_private() && !ip.is_loopback() && !is_tailscale_cgnat(ip)
}

fn detect_local_ipv4() -> Option<Ipv4Addr> {
    // Prefer local RFC1918 LAN route (avoid Tailscale CGNAT 100.64.0.0/10 exit-node trap)
    for target in [
        "192.168.1.1:80",
        "192.168.0.1:80",
        "10.0.0.1:80",
        "172.16.0.1:80",
        "8.8.8.8:80",
    ] {
        if let Ok(sock) = UdpSocket::bind("0.0.0.0:0") {
            if sock.connect(target).is_ok() {
                if let Ok(addr) = sock.local_addr() {
                    if let IpAddr::V4(v4) = addr.ip() {
                        if is_private_lan_ipv4(v4) {
                            return Some(v4);
                        }
                    }
                }
            }
        }
    }
    let sock = UdpSocket::bind("0.0.0.0:0").ok()?;
    sock.connect("8.8.8.8:80").ok()?;
    match sock.local_addr().ok()?.ip() {
        IpAddr::V4(v4) if !v4.is_loopback() => Some(v4),
        _ => None,
    }
}

fn extract_candidate_host(raw: &str) -> String {
    let lower = raw.trim().to_ascii_lowercase();
    let without_scheme = lower
        .strip_prefix("http://")
        .or_else(|| lower.strip_prefix("https://"))
        .or_else(|| lower.strip_prefix("ws://"))
        .or_else(|| lower.strip_prefix("wss://"))
        .unwrap_or(&lower);
    let authority = without_scheme.split('/').next().unwrap_or("");
    let host_port = authority.rsplit('@').next().unwrap_or("");
    let host_only = host_port.split(':').next().unwrap_or("");
    host_only.trim().to_string()
}

fn assert_rust_safety_guard(op: &str, params: &Value) -> Result<(), String> {
    if MUTATING_OPS.contains(&op) {
        for key in TARGET_HOST_KEYS {
            if let Some(raw_val) = params.get(*key).and_then(|v| v.as_str()) {
                let candidate = extract_candidate_host(raw_val);
                if PROTECTED_BOARD_IPS.contains(&candidate.as_str()) {
                    return Err(format!(
                        "ระบบป้องกันชั้น Rust บล็อกคำสั่ง '{}' ไปยังบอร์ดหลักเดิม {} เด็ดขาด (พารามิเตอร์ {})",
                        op, candidate, key
                    ));
                }
            }
        }
        if let Some(targets) = params.get("targets").and_then(|v| v.as_array()) {
            for item in targets {
                if let Some(raw_ip) = item.as_str() {
                    let candidate = extract_candidate_host(raw_ip);
                    if PROTECTED_BOARD_IPS.contains(&candidate.as_str()) {
                        return Err(format!(
                            "ระบบป้องกันชั้น Rust บล็อกคำสั่ง '{}' ไปยังบอร์ดหลักเดิม {} เด็ดขาด (targets)",
                            op, candidate
                        ));
                    }
                } else if let Some(obj) = item.as_object() {
                    for key in TARGET_HOST_KEYS {
                        if let Some(raw_val) = obj.get(*key).and_then(|v| v.as_str()) {
                            let candidate = extract_candidate_host(raw_val);
                            if PROTECTED_BOARD_IPS.contains(&candidate.as_str()) {
                                return Err(format!(
                                    "ระบบป้องกันชั้น Rust บล็อกคำสั่ง '{}' ไปยังบอร์ดหลักเดิม {} เด็ดขาด (targets.{})",
                                    op, candidate, key
                                ));
                            }
                        }
                    }
                }
            }
        }
        if let Some(profiles) = params.get("wifi_profiles").and_then(|v| v.as_array()) {
            for item in profiles {
                if let Some(raw_host) = item.get("master_host").and_then(|v| v.as_str()) {
                    let candidate = extract_candidate_host(raw_host);
                    if PROTECTED_BOARD_IPS.contains(&candidate.as_str()) {
                        return Err(format!(
                            "ระบบป้องกันชั้น Rust บล็อกคำสั่ง '{}' ไปยังบอร์ดหลักเดิม {} เด็ดขาด (wifi_profiles.master_host)",
                            op, candidate
                        ));
                    }
                }
            }
        }
    }
    Ok(())
}

static LOCAL_ENV_PATH: OnceLock<Option<PathBuf>> = OnceLock::new();
static LOCAL_ENV_CACHE: OnceLock<std::sync::Mutex<(Option<SystemTime>, HashMap<String, String>)>> =
    OnceLock::new();

fn read_local_env_key(key: &str) -> String {
    let env_path_opt = LOCAL_ENV_PATH.get_or_init(|| {
        resolve_repo_root().ok().map(|root| root.join(".env"))
    });
    let Some(env_path) = env_path_opt else {
        return String::new();
    };

    let current_mtime = std::fs::metadata(env_path).ok().and_then(|m| m.modified().ok());
    let cache_mutex = LOCAL_ENV_CACHE.get_or_init(|| {
        std::sync::Mutex::new((None, HashMap::new()))
    });

    if let Ok(mut guard) = cache_mutex.lock() {
        if guard.0.is_some() && guard.0 == current_mtime {
            return guard.1.get(key).cloned().unwrap_or_default();
        }
        let mut parsed = HashMap::new();
        if let Ok(content) = std::fs::read_to_string(env_path) {
            for line in content.lines() {
                let trimmed = line.trim();
                if trimmed.is_empty() || trimmed.starts_with('#') {
                    continue;
                }
                if let Some((k, v)) = trimmed.split_once('=') {
                    parsed.insert(
                        k.trim().to_string(),
                        v.trim().trim_matches('"').trim_matches('\'').to_string(),
                    );
                }
            }
        }
        guard.0 = current_mtime;
        guard.1 = parsed;
        return guard.1.get(key).cloned().unwrap_or_default();
    }
    String::new()
}

fn parse_http_url(base_url: &str, default_port: u16) -> Result<(String, u16, String), String> {
    let trimmed = base_url.trim().trim_end_matches('/');
    let without_scheme = if let Some(rest) = trimmed.strip_prefix("http://") {
        rest
    } else if trimmed.starts_with("https://") {
        return Err("USE_PYTHON_HTTPS".to_string());
    } else {
        trimmed
    };
    let (authority, prefix_path) = match without_scheme.find('/') {
        Some(idx) => (&without_scheme[..idx], &without_scheme[idx..]),
        None => (without_scheme, ""),
    };
    let (host, port) = match authority.rsplit_once(':') {
        Some((h, p)) => (
            h.trim().to_string(),
            p.trim().parse::<u16>().unwrap_or(default_port),
        ),
        None => (authority.trim().to_string(), default_port),
    };
    if host.is_empty() {
        return Err("ที่อยู่บอร์ดไม่ถูกต้อง".to_string());
    }
    Ok((host, port, prefix_path.to_string()))
}

fn percent_encode_segment(input: &str) -> String {
    let mut out = String::with_capacity(input.len());
    for b in input.bytes() {
        match b {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'~' => {
                out.push(b as char);
            }
            _ => {
                out.push_str(&format!("%{:02X}", b));
            }
        }
    }
    out
}

fn decode_chunked_body(raw: &[u8]) -> Vec<u8> {
    let mut out = Vec::new();
    let mut i = 0usize;
    while i < raw.len() {
        let mut line_end = i;
        while line_end + 1 < raw.len() && !(raw[line_end] == b'\r' && raw[line_end + 1] == b'\n') {
            line_end += 1;
        }
        if line_end + 1 >= raw.len() {
            break;
        }
        let size_str = String::from_utf8_lossy(&raw[i..line_end]);
        let size_hex = size_str.split(';').next().unwrap_or("").trim();
        let chunk_len = usize::from_str_radix(size_hex, 16).unwrap_or(0);
        i = line_end + 2;
        if chunk_len == 0 || i + chunk_len > raw.len() {
            break;
        }
        out.extend_from_slice(&raw[i..i + chunk_len]);
        i += chunk_len;
        if i + 1 < raw.len() && raw[i] == b'\r' && raw[i + 1] == b'\n' {
            i += 2;
        }
    }
    out
}

async fn native_http_json(
    host: &str,
    port: u16,
    method: &str,
    path: &str,
    headers: &[(&str, &str)],
    body_json: Option<&Value>,
    timeout_ms: u64,
) -> Result<Value, String> {
    let addr = format!("{}:{}", host, port);
    let mut stream = tokio::time::timeout(
        Duration::from_millis(timeout_ms),
        TcpStream::connect(&addr),
    )
    .await
    .map_err(|_| format!("หมดเวลาเชื่อมต่อ {} ({}ms)", addr, timeout_ms))?
    .map_err(|e| format!("เชื่อมต่อ {} ไม่สำเร็จ: {}", addr, e))?;

    let body_bytes = match body_json {
        Some(v) => v.to_string().into_bytes(),
        None => Vec::new(),
    };

    let mut req = format!(
        "{} {} HTTP/1.1\r\nHost: {}:{}\r\nConnection: close\r\nAccept: application/json\r\n",
        method, path, host, port
    );
    for (k, v) in headers {
        if !v.is_empty() {
            req.push_str(&format!("{}: {}\r\n", k, v));
        }
    }
    if body_json.is_some() {
        req.push_str("Content-Type: application/json\r\n");
        req.push_str(&format!("Content-Length: {}\r\n", body_bytes.len()));
    }
    req.push_str("\r\n");

    let write_res = tokio::time::timeout(Duration::from_millis(timeout_ms), async {
        stream.write_all(req.as_bytes()).await?;
        if !body_bytes.is_empty() {
            stream.write_all(&body_bytes).await?;
        }
        stream.flush().await
    })
    .await;
    match write_res {
        Ok(Ok(())) => {}
        Ok(Err(e)) => return Err(format!("ส่งคำขอไป {} ไม่สำเร็จ: {}", addr, e)),
        Err(_) => return Err(format!("หมดเวลาส่งคำขอไป {}", addr)),
    }

    let mut raw = Vec::with_capacity(4096);
    let mut header_end: Option<usize> = None;
    let mut content_length: Option<usize> = None;
    let mut is_chunked = false;

    let read_res = tokio::time::timeout(Duration::from_millis(timeout_ms), async {
        let mut chunk = [0u8; 4096];
        loop {
            let n = stream.read(&mut chunk).await?;
            if n == 0 {
                break;
            }
            raw.extend_from_slice(&chunk[..n]);

            if header_end.is_none() {
                if let Some(pos) = raw.windows(4).position(|w| w == b"\r\n\r\n") {
                    header_end = Some(pos);
                    let hdr_lower = String::from_utf8_lossy(&raw[..pos]).to_ascii_lowercase();
                    for line in hdr_lower.lines() {
                        if let Some(val) = line.strip_prefix("content-length:") {
                            if let Ok(cl) = val.trim().parse::<usize>() {
                                content_length = Some(cl);
                            }
                        } else if line.starts_with("transfer-encoding:") && line.contains("chunked") {
                            is_chunked = true;
                        }
                    }
                }
            }

            if let Some(sep) = header_end {
                let body_start = sep + 4;
                if let Some(cl) = content_length {
                    if raw.len() >= body_start + cl {
                        break;
                    }
                } else if is_chunked {
                    let body = &raw[body_start..];
                    if body == b"0\r\n\r\n" || body.ends_with(b"\r\n0\r\n\r\n") {
                        break;
                    }
                }
            }
        }
        Ok::<(), std::io::Error>(())
    })
    .await;
    match read_res {
        Ok(Ok(())) => {}
        Ok(Err(e)) => return Err(format!("อ่านคำตอบจาก {} ไม่สำเร็จ: {}", addr, e)),
        Err(_) => return Err(format!("หมดเวลารอคำตอบจาก {}", addr)),
    }

    let sep = header_end
        .or_else(|| raw.windows(4).position(|w| w == b"\r\n\r\n"))
        .ok_or_else(|| "รูปแบบคำตอบ HTTP ไม่ถูกต้อง".to_string())?;
    let header_text = String::from_utf8_lossy(&raw[..sep]);
    let body_raw = &raw[sep + 4..];
    let body_slice = match content_length {
        Some(cl) if body_raw.len() > cl => &body_raw[..cl],
        _ => body_raw,
    };

    let status_code = header_text
        .lines()
        .next()
        .and_then(|l| l.split_whitespace().nth(1))
        .and_then(|s| s.parse::<u16>().ok())
        .unwrap_or(0);

    let decoded = if is_chunked {
        decode_chunked_body(body_slice)
    } else {
        body_slice.to_vec()
    };
    let body_str = String::from_utf8_lossy(&decoded).trim().to_string();

    if status_code < 200 || status_code >= 300 {
        let detail = serde_json::from_str::<Value>(&body_str)
            .ok()
            .and_then(|v| {
                v.get("detail")
                    .or_else(|| v.get("error"))
                    .and_then(|d| d.as_str())
                    .map(|s| s.to_string())
            })
            .unwrap_or_else(|| format!("HTTP {} {}", status_code, body_str));
        return Err(detail);
    }

    if body_str.is_empty() {
        return Ok(json!({ "ok": true }));
    }
    serde_json::from_str::<Value>(&body_str)
        .map_err(|e| format!("แปลง JSON จากบอร์ดไม่สำเร็จ: {}", e))
}

async fn try_native_http_op(op: &str, params: &Value) -> Option<Result<Value, String>> {
    match op {
        "ping" => Some(Ok(json!({ "pong": true, "version": "3.1.0-native" }))),
        "esp32_inspect_lan" => {
            let ip = params.get("ip").and_then(|v| v.as_str()).unwrap_or("").trim();
            if ip.is_empty() {
                return Some(Err("กรุณากรอก IP บอร์ดลูก".to_string()));
            }
            Some(native_http_json(ip, 8081, "GET", "/api/info", &[], None, 4000).await)
        }
        "esp32_direct_config" => {
            let ip = params.get("ip").and_then(|v| v.as_str()).unwrap_or("").trim();
            if ip.is_empty() {
                return Some(Err("กรุณากรอก IP บอร์ดลูก".to_string()));
            }
            let token = params
                .get("node_token")
                .and_then(|v| v.as_str())
                .map(|s| s.trim().to_string())
                .filter(|s| !s.is_empty())
                .unwrap_or_else(|| read_local_env_key("NODE_TOKEN"));
            let mut body_map = serde_json::Map::new();
            if let Some(obj) = params.as_object() {
                for (k, v) in obj {
                    if k == "node_token_new" && !v.is_null() {
                        body_map.insert("node_token".to_string(), v.clone());
                    } else if k != "ip" && k != "node_token" && !v.is_null() {
                        body_map.insert(k.clone(), v.clone());
                    }
                }
            }
            let body_val = Value::Object(body_map);
            let hdrs = [("x-node-token", token.as_str())];
            Some(native_http_json(ip, 8081, "POST", "/api/config", &hdrs, Some(&body_val), 6000).await)
        }
        "fetch_nodes"
        | "toggle_node"
        | "control_node_relay"
        | "control_node_volume"
        | "rename_node"
        | "delete_node"
        | "esp32_update_config"
        | "batch_repoint_nodes"
        | "node_action"
        | "master_emergency_stop"
        | "master_health_http"
        | "master_storage_info"
        | "storage_delete_file"
        | "storage_prune_cache"
        | "storage_toggle_lock" => {
            let base_url = params
                .get("base_url")
                .and_then(|v| v.as_str())
                .unwrap_or("http://127.0.0.1:8000");
            let (host, port, prefix) = match parse_http_url(base_url, 8000) {
                Ok(parsed) => parsed,
                Err(e) if e == "USE_PYTHON_HTTPS" => return None,
                Err(e) => return Some(Err(e)),
            };
            let api_key = params
                .get("api_key")
                .and_then(|v| v.as_str())
                .map(|s| s.trim().to_string())
                .filter(|s| !s.is_empty())
                .unwrap_or_else(|| read_local_env_key("PA_API_KEY"));
            let hdrs = [("X-API-Key", api_key.as_str())];

            let (method, rel_path, body_opt): (&str, String, Option<Value>) = match op {
                "fetch_nodes" => ("GET", "/api/nodes".to_string(), None),
                "master_health_http" => ("GET", "/api/health".to_string(), None),
                "master_storage_info" => ("GET", "/api/system/storage".to_string(), None),
                "master_emergency_stop" => ("POST", "/api/emergency-stop".to_string(), Some(json!({}))),
                "toggle_node" => {
                    let nid = percent_encode_segment(params.get("node_id").and_then(|v| v.as_str()).unwrap_or(""));
                    let enabled = params.get("enabled").and_then(|v| v.as_bool()).unwrap_or(true);
                    ("POST", format!("/api/nodes/{}/toggle", nid), Some(json!({ "enabled": enabled })))
                }
                "control_node_relay" => {
                    let nid = percent_encode_segment(params.get("node_id").and_then(|v| v.as_str()).unwrap_or(""));
                    let st = match params.get("state") {
                        Some(Value::Bool(b)) => if *b { 1 } else { 0 },
                        Some(Value::Number(n)) => if n.as_i64().unwrap_or(0) != 0 { 1 } else { 0 },
                        _ => 0,
                    };
                    ("POST", format!("/api/nodes/{}/relay", nid), Some(json!({ "state": st })))
                }
                "control_node_volume" => {
                    let nid = percent_encode_segment(params.get("node_id").and_then(|v| v.as_str()).unwrap_or(""));
                    let vol = params.get("volume").and_then(|v| v.as_i64()).unwrap_or(80);
                    ("POST", format!("/api/nodes/{}/volume", nid), Some(json!({ "volume": vol })))
                }
                "rename_node" => {
                    let nid = percent_encode_segment(params.get("node_id").and_then(|v| v.as_str()).unwrap_or(""));
                    let name = params.get("name").and_then(|v| v.as_str()).unwrap_or("");
                    ("POST", format!("/api/nodes/{}/rename", nid), Some(json!({ "name": name })))
                }
                "delete_node" => {
                    let nid = percent_encode_segment(params.get("node_id").and_then(|v| v.as_str()).unwrap_or(""));
                    ("DELETE", format!("/api/nodes/{}", nid), None)
                }
                "esp32_update_config" => {
                    let nid = percent_encode_segment(params.get("node_id").and_then(|v| v.as_str()).unwrap_or(""));
                    let ip_mode = params.get("ip_mode").and_then(|v| v.as_str()).unwrap_or("").to_ascii_lowercase();
                    let mut m = serde_json::Map::new();
                    if let Some(obj) = params.as_object() {
                        for (k, v) in obj {
                            if matches!(k.as_str(), "base_url" | "api_key" | "node_id") || v.is_null() {
                                continue;
                            }
                            if let Some(s) = v.as_str() {
                                if s.trim().is_empty() && !(k == "static_ip" && ip_mode == "dhcp") {
                                    continue;
                                }
                            }
                            m.insert(k.clone(), v.clone());
                        }
                    }
                    ("POST", format!("/api/nodes/{}/config", nid), Some(Value::Object(m)))
                }
                "batch_repoint_nodes" => {
                    let mut m = serde_json::Map::new();
                    if let Some(obj) = params.as_object() {
                        for (k, v) in obj {
                            if !matches!(k.as_str(), "base_url" | "api_key") && !v.is_null() {
                                m.insert(k.clone(), v.clone());
                            }
                        }
                    }
                    ("POST", "/api/nodes/batch-config".to_string(), Some(Value::Object(m)))
                }
                "node_action" => {
                    let nid = percent_encode_segment(params.get("node_id").and_then(|v| v.as_str()).unwrap_or(""));
                    let action = params.get("action").and_then(|v| v.as_str()).unwrap_or("self_test");
                    ("POST", format!("/api/nodes/{}/action", nid), Some(json!({ "action": action })))
                }
                "storage_delete_file" => {
                    let fk = params.get("file_key").and_then(|v| v.as_str()).unwrap_or("");
                    ("POST", "/api/system/storage/delete".to_string(), Some(json!({ "file_key": fk })))
                }
                "storage_prune_cache" => {
                    let mode = params.get("mode").and_then(|v| v.as_str()).unwrap_or("cache");
                    ("POST", "/api/system/storage/prune".to_string(), Some(json!({ "mode": mode })))
                }
                "storage_toggle_lock" => {
                    let fk = params.get("file_key").and_then(|v| v.as_str()).unwrap_or("");
                    let ad = params.get("auto_delete").and_then(|v| v.as_bool()).unwrap_or(true);
                    ("POST", "/api/system/storage/toggle-lock".to_string(), Some(json!({ "file_key": fk, "auto_delete": ad })))
                }
                _ => return None,
            };

            let full_path = format!("{}{}", prefix, rel_path);
            let res = native_http_json(&host, port, method, &full_path, &hdrs, body_opt.as_ref(), 8000).await;
            if op == "fetch_nodes" {
                return Some(res.map(|v| {
                    if v.get("nodes").is_some() {
                        v
                    } else {
                        json!({ "nodes": [] })
                    }
                }));
            }
            Some(res)
        }
        _ => None,
    }
}

#[tauri::command]
async fn check_environment() -> Result<EnvCheckInfo, String> {
    let has_repo = resolve_repo_root().is_ok();
    let py_opt = resolve_python_command().await;
    let has_python = py_opt.is_some();
    let local_lan_ip = detect_local_ipv4()
        .map(|ip| ip.to_string())
        .unwrap_or_else(|| "127.0.0.1".to_string());
    Ok(EnvCheckInfo {
        has_repo,
        has_python,
        python_cmd: py_opt.unwrap_or_default(),
        local_lan_ip,
        standalone_mode: !(has_repo && has_python),
    })
}

/// Subnet mask that belongs to `ip` in the output of `ipconfig`. Looks at the numbers only, so any Windows language works.
fn parse_ipconfig_mask(raw: &str, ip: Ipv4Addr) -> Option<Ipv4Addr> {
    let address = |line: &str| -> Option<Ipv4Addr> {
        let value = line.rsplit(": ").next()?.trim();
        value.split(|c: char| c != '.' && !c.is_ascii_digit()).next()?.parse().ok()
    };
    let mut lines = raw.lines().skip_while(|line| address(line) != Some(ip)).skip(1);
    let mask = address(lines.next()?)?;
    let bits = u32::from(mask);
    (bits != 0 && bits.leading_ones() + bits.trailing_zeros() == 32).then_some(mask)
}

async fn detect_subnet_mask(ip: Ipv4Addr) -> Ipv4Addr {
    let fallback = Ipv4Addr::new(255, 255, 255, 0);
    #[cfg(windows)]
    {
        let mut cmd = Command::new("ipconfig");
        cmd.creation_flags(CREATE_NO_WINDOW);
        if let Ok(Ok(out)) = tokio::time::timeout(Duration::from_secs(5), cmd.output()).await {
            return parse_ipconfig_mask(&String::from_utf8_lossy(&out.stdout), ip).unwrap_or(fallback);
        }
    }
    let _ = ip;
    fallback
}

/// Every address to look at: the PC's whole network, at most a /22 (1022 addresses). Never the protected board.
fn scan_targets(ip: Ipv4Addr, mask: Ipv4Addr) -> Vec<Ipv4Addr> {
    let mask = u32::from(mask) | 0xFFFF_FC00;
    let network = u32::from(ip) & mask;
    let broadcast = network | !mask;
    (network.saturating_add(1)..broadcast)
        .map(Ipv4Addr::from)
        .filter(|a| *a != ip && !PROTECTED_BOARD_IPS.contains(&a.to_string().as_str()))
        .collect()
}

#[tauri::command]
async fn scan_lan_boards() -> Result<Vec<LanBoardInfo>, String> {
    let local_ip = detect_local_ipv4().unwrap_or(Ipv4Addr::new(192, 168, 1, 1));
    let targets = scan_targets(local_ip, detect_subnet_mask(local_ip).await);
    let sem = Arc::new(tokio::sync::Semaphore::new(128));
    let mut handles = Vec::with_capacity(targets.len());

    for ip in targets {
        let permit_sem = sem.clone();
        handles.push(tokio::spawn(async move {
            let _permit = permit_sem.acquire_owned().await.ok()?;
            let ip_str = ip.to_string();
            let ssh_addr = SocketAddr::new(IpAddr::V4(ip), 22);
            let esp_addr = SocketAddr::new(IpAddr::V4(ip), 8081);
            let api_addr = SocketAddr::new(IpAddr::V4(ip), 8000);
            let (ssh_res, esp_res, api_res) = tokio::join!(
                tokio::time::timeout(Duration::from_millis(600), TcpStream::connect(ssh_addr)),
                tokio::time::timeout(Duration::from_millis(600), TcpStream::connect(esp_addr)),
                tokio::time::timeout(Duration::from_millis(600), TcpStream::connect(api_addr)),
            );
            let ssh_open = ssh_res.map(|r| r.is_ok()).unwrap_or(false);
            let raw_esp32_open = esp_res.map(|r| r.is_ok()).unwrap_or(false);
            let raw_api_open = api_res.map(|r| r.is_ok()).unwrap_or(false);
            // Verify port 8081 is actually a PTC Voice ESP32-C3 child node (/api/info)
            let esp32_open = if raw_esp32_open {
                native_http_json(&ip_str, 8081, "GET", "/api/info", &[], None, 1200)
                    .await
                    .map(|v| {
                        v.get("node_id").and_then(|x| x.as_str()).map(|s| !s.trim().is_empty()).unwrap_or(false)
                            || v.get("master_host").is_some()
                            || v.get("ip_mode").is_some()
                    })
                    .unwrap_or(false)
            } else {
                false
            };
            // Verify port 8000 is actually a PTC Voice Master API (/api/health)
            let master_api_open = if raw_api_open {
                native_http_json(&ip_str, 8000, "GET", "/api/health", &[], None, 1200)
                    .await
                    .map(|v| v.get("status").is_some() || v.get("ok").is_some())
                    .unwrap_or(false)
            } else {
                false
            };
            if ssh_open || esp32_open || master_api_open {
                let protected = PROTECTED_BOARD_IPS.contains(&ip_str.as_str());
                let (role, label) = if protected {
                    ("protected".to_string(), "บอร์ดหลักเดิม (ห้ามแก้ไข)".to_string())
                } else if master_api_open {
                    ("master".to_string(), "บอร์ดแม่ (พร้อมใช้งาน)".to_string())
                } else if esp32_open && !ssh_open {
                    ("child".to_string(), "บอร์ดลูก (พร้อมเชื่อมต่อ)".to_string())
                } else {
                    ("master".to_string(), "บอร์ดแม่ (รอติดตั้งระบบ)".to_string())
                };
                Some(LanBoardInfo {
                    ip: ip_str,
                    ssh_open,
                    esp32_open,
                    master_api_open,
                    protected,
                    role,
                    label,
                })
            } else {
                None
            }
        }));
    }

    let mut found = Vec::new();
    for h in handles {
        if let Ok(Some(item)) = h.await {
            found.push(item);
        }
    }
    // Sort: active masters first, then children, then other boards, protected last
    found.sort_by(|a, b| {
        let rank = |x: &LanBoardInfo| -> u8 {
            if x.protected {
                4
            } else if x.master_api_open {
                0
            } else if x.role == "child" {
                1
            } else {
                2
            }
        };
        rank(a).cmp(&rank(b)).then_with(|| a.ip.cmp(&b.ip))
    });
    Ok(found)
}

#[tauri::command]
async fn run_bridge_job(
    app: AppHandle,
    state: State<'_, TaskManager>,
    job_id: String,
    op: String,
    params: Value,
) -> Result<Value, String> {
    assert_rust_safety_guard(&op, &params)?;

    // Exclusive lock guard: prevents duplicate concurrent USB flash / SSH mutations at Rust level
    let _exclusive_guard = try_acquire_exclusive_slot(&state, &op, &job_id).await?;

    // Fast Native Rust path: works on fresh user PCs with ZERO Python / Repo dependencies!
    if let Some(native_res) = try_native_http_op(&op, &params).await {
        return native_res;
    }

    let repo_root = resolve_repo_root()?;
    let worker_script = repo_root.join("tools").join("pa_bridge_worker.py");
    let py_cmd = resolve_python_command().await.ok_or_else(|| {
        "เครื่องนี้ยังไม่ได้ติดตั้ง Python — คำสั่งตั้งค่า SSH / แฟลชสาย USB ต้องใช้ Python 3.10+ (ส่วนการคุมโซนลำโพงและย้ายบอร์ดผ่าน LAN ใช้งานได้ทันทีโดยไม่ต้องลง Python)".to_string()
    })?;

    let mut cmd = Command::new(&py_cmd);
    cmd.arg(&worker_script)
        .current_dir(&repo_root)
        .env("PYTHONUTF8", "1")
        .env("PYTHONUNBUFFERED", "1")
        .env("PYTHONIOENCODING", "utf-8")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());

    #[cfg(windows)]
    cmd.creation_flags(CREATE_NO_WINDOW);

    let mut child = cmd
        .spawn()
        .map_err(|e| format!("ไม่สามารถเปิด Python worker ได้: {}", e))?;

    if let Some(pid) = child.id() {
        state.active_pids.lock().await.insert(job_id.clone(), pid);
    }

    let req_line = json!({
        "id": job_id,
        "op": op,
        "params": params
    })
    .to_string()
        + "\n";

    if let Some(mut stdin) = child.stdin.take() {
        let _ = stdin.write_all(req_line.as_bytes()).await;
        let _ = stdin.shutdown().await;
    }

    let stdout = child
        .stdout
        .take()
        .ok_or_else(|| "ไม่สามารถอ่าน stdout จาก Python worker".to_string())?;
    let stderr_task = child.stderr.take().map(|stderr| {
        let app_clone = app.clone();
        let job_id_clone = job_id.clone();
        tokio::spawn(async move {
            let mut err_reader = BufReader::new(stderr).lines();
            while let Ok(Some(line)) = err_reader.next_line().await {
                let trimmed = line.trim();
                if !trimmed.is_empty() {
                    let _ = app_clone.emit(
                        "job-event",
                        json!({
                            "id": job_id_clone,
                            "type": "log",
                            "stream": "stderr",
                            "line": trimmed
                        }),
                    );
                }
            }
        })
    });
    let mut reader = BufReader::new(stdout).lines();

    let mut final_result: Option<Value> = None;

    while let Ok(Some(line)) = reader.next_line().await {
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        if let Ok(val) = serde_json::from_str::<Value>(trimmed) {
            let _ = app.emit("job-event", val.clone());
            if val.get("type").and_then(|t| t.as_str()) == Some("result") {
                final_result = Some(val);
            }
        } else {
            let _ = app.emit(
                "job-event",
                json!({
                    "id": job_id,
                    "type": "log",
                    "stream": "stdout",
                    "line": trimmed
                }),
            );
        }
    }

    if let Some(handle) = stderr_task {
        let _ = handle.await;
    }
    let _ = child.wait().await;
    state.active_pids.lock().await.remove(&job_id);

    match final_result {
        Some(res) => {
            if res.get("ok").and_then(|v| v.as_bool()) == Some(true) {
                Ok(res.get("data").cloned().unwrap_or(json!({})))
            } else {
                Err(res
                    .get("error")
                    .and_then(|v| v.as_str())
                    .unwrap_or("คำสั่งล้มเหลว")
                    .to_string())
            }
        }
        None => Err("งานถูกยกเลิกหรือไม่ได้รับผลลัพธ์จาก Python worker".to_string()),
    }
}

#[tauri::command]
async fn open_code_editor(state: State<'_, TaskManager>) -> Result<String, String> {
    let mut slot = state.code_editor.lock().await;
    if let Some(editor) = slot.as_mut() {
        if matches!(editor.child.try_wait(), Ok(None)) {
            return Ok(editor.url.clone());
        }
    }
    *slot = None;
    let repo_root = resolve_repo_root().map_err(|_| "ไม่พบโฟลเดอร์โปรเจกต์บนคอมเครื่องนี้".to_string())?;
    let py_cmd = resolve_python_command().await.ok_or("คอมเครื่องนี้ยังไม่ได้ติดตั้ง Python")?;
    let mut cmd = Command::new(&py_cmd);
    cmd.arg(repo_root.join("tools").join("code_server.py"))
        .current_dir(&repo_root)
        .env("PYTHONUTF8", "1")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .kill_on_drop(true);
    #[cfg(windows)]
    cmd.creation_flags(CREATE_NO_WINDOW);
    let mut child = cmd.spawn().map_err(|e| format!("เปิดตัวแก้ไขไม่ได้: {}", e))?;
    let stdin = child.stdin.take();
    let stdout = child.stdout.take().ok_or("เปิดตัวแก้ไขไม่ได้")?;
    let mut lines = BufReader::new(stdout).lines();
    let line = tokio::time::timeout(Duration::from_secs(40), lines.next_line())
        .await
        .map_err(|_| "ตัวแก้ไขเปิดนานเกินไป ลองอีกครั้ง".to_string())?
        .ok()
        .flatten()
        .ok_or("ตัวแก้ไขปิดตัวเองก่อนเปิดเสร็จ")?;
    let answer: Value = serde_json::from_str(&line).map_err(|_| "ตัวแก้ไขตอบผิดรูปแบบ".to_string())?;
    if let Some(reason) = answer.get("error").and_then(|v| v.as_str()) {
        return Err(reason.to_string());
    }
    let url = answer.get("url").and_then(|v| v.as_str()).ok_or("ตัวแก้ไขตอบผิดรูปแบบ")?.to_string();
    *slot = Some(CodeEditor { child, _stdin: stdin, url: url.clone() });
    Ok(url)
}

#[tauri::command]
async fn cancel_job(state: State<'_, TaskManager>, job_id: String) -> Result<bool, String> {
    let pid_opt = state.active_pids.lock().await.remove(&job_id);
    if let Some(pid) = pid_opt {
        #[cfg(windows)]
        {
            let mut kill_cmd = Command::new("taskkill");
            kill_cmd
                .args(["/PID", &pid.to_string(), "/T", "/F"])
                .creation_flags(CREATE_NO_WINDOW);
            let _ = kill_cmd.status().await;
        }
        #[cfg(not(windows))]
        {
            let _ = Command::new("kill")
                .args(["-9", &pid.to_string()])
                .status()
                .await;
        }
        Ok(true)
    } else {
        Ok(false)
    }
}

fn parse_arp_table_for_ip(output: &str, target_ip: &str) -> Option<String> {
    for line in output.lines() {
        let parts: Vec<&str> = line.split_whitespace().collect();
        if parts.len() >= 2 && parts[0] == target_ip {
            let mac = parts[1].trim();
            if mac.contains('-') || mac.contains(':') {
                let low = mac.to_ascii_lowercase();
                if low != "ff-ff-ff-ff-ff-ff" && low != "00-00-00-00-00-00" && low != "ff:ff:ff:ff:ff:ff" {
                    return Some(mac.to_ascii_uppercase().replace('-', ":"));
                }
            }
        }
    }
    None
}

fn is_ping_reply_alive(stdout: &str) -> bool {
    let low = stdout.to_ascii_lowercase();
    low.contains("ttl=") && !low.contains("unreachable") && !low.contains("timed out")
}

async fn probe_tcp_port(ip: Ipv4Addr, port: u16) -> Option<u16> {
    let addr = format!("{}:{}", ip, port);
    if tokio::time::timeout(Duration::from_millis(280), tokio::net::TcpStream::connect(&addr))
        .await
        .map(|r| r.is_ok())
        .unwrap_or(false)
    {
        Some(port)
    } else {
        None
    }
}

#[tauri::command]
async fn check_ip_conflict(target_ip: String, exclude_ips: Option<Vec<String>>) -> Result<Value, String> {
    let ip = target_ip.trim().to_string();
    let parsed: Ipv4Addr = ip
        .parse()
        .map_err(|_| format!("รูปแบบ IP ไม่ถูกต้อง: {}", ip))?;
    if PROTECTED_BOARD_IPS.contains(&ip.as_str()) {
        return Ok(json!({
            "ip": ip,
            "conflict": true,
            "reason": "IP นี้เป็นบอร์ดใช้งานจริงที่ถูกล็อกปกป้อง ห้ามใช้งาน",
            "mac": "",
            "source": "protected"
        }));
    }
    let excluded: Vec<String> = exclude_ips
        .unwrap_or_default()
        .into_iter()
        .map(|s| s.trim().to_string())
        .collect();
    if excluded.iter().any(|e| e == &ip) {
        return Ok(json!({
            "ip": ip,
            "conflict": false,
            "reason": "เป็น IP ปัจจุบันของอุปกรณ์นี้เอง",
            "mac": "",
            "source": "self"
        }));
    }

    // 1. Trigger ARP resolution via fast ping (parse TTL= in stdout; Windows returns exit 0 on unreachable!)
    let mut ping_cmd = Command::new("ping");
    #[cfg(target_os = "windows")]
    {
        ping_cmd.args(["-n", "1", "-w", "400", &ip]);
        ping_cmd.creation_flags(0x08000000);
    }
    #[cfg(not(target_os = "windows"))]
    {
        ping_cmd.args(["-c", "1", "-W", "1", &ip]);
    }
    let ping_ok = ping_cmd
        .output()
        .await
        .ok()
        .map(|o| is_ping_reply_alive(&String::from_utf8_lossy(&o.stdout)))
        .unwrap_or(false);

    // 2. Check L2 ARP table (catches devices even when Windows Firewall blocks ICMP & TCP)
    let mut arp_cmd = Command::new("arp");
    arp_cmd.args(["-a", &ip]);
    #[cfg(target_os = "windows")]
    {
        arp_cmd.creation_flags(0x08000000);
    }
    let arp_mac = arp_cmd
        .output()
        .await
        .ok()
        .and_then(|o| parse_arp_table_for_ip(&String::from_utf8_lossy(&o.stdout), &ip));

    // 3. Parallel TCP probe on common LAN ports (max 280ms total instead of 1400ms sequential)
    let tcp_port_hit: Option<u16> = if !ping_ok && arp_mac.is_none() {
        let (p22, p80, p443, p8000, p8081) = tokio::join!(
            probe_tcp_port(parsed, 22),
            probe_tcp_port(parsed, 80),
            probe_tcp_port(parsed, 443),
            probe_tcp_port(parsed, 8000),
            probe_tcp_port(parsed, 8081),
        );
        p22.or(p80).or(p443).or(p8000).or(p8081)
    } else {
        None
    };

    let conflict = ping_ok || arp_mac.is_some() || tcp_port_hit.is_some();
    let reason = if let Some(ref mac) = arp_mac {
        format!("พบอุปกรณ์อื่นในวงแลนใช้ IP นี้อยู่แล้ว (MAC: {})", mac)
    } else if ping_ok {
        "พบอุปกรณ์ตอบสนอง Ping ที่ IP นี้อยู่แล้ว".to_string()
    } else if let Some(p) = tcp_port_hit {
        format!("พบอุปกรณ์เปิดพอร์ต {} ที่ IP นี้อยู่แล้ว", p)
    } else {
        "IP นี้ว่างพร้อมใช้งาน".to_string()
    };

    Ok(json!({
        "ip": ip,
        "conflict": conflict,
        "reason": reason,
        "mac": arp_mac.unwrap_or_default(),
        "source": if conflict { "lan_probe" } else { "free" }
    }))
}

#[tauri::command]
fn show_main_window(window: tauri::WebviewWindow) {
    let _ = window.maximize();
    let _ = window.show();
    let _ = window.set_focus();
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
fn parse_windows_netsh_ssid(raw: &str) -> Option<String> {
    let mut connected = false;
    let mut ssid_found: Option<String> = None;
    for line in raw.lines() {
        let trimmed = line.trim();
        let lower = trimmed.to_ascii_lowercase();
        if lower.starts_with("state") {
            if let Some((_, val)) = trimmed.split_once(':') {
                let v = val.trim().to_ascii_lowercase();
                if v == "connected" {
                    connected = true;
                }
            }
        } else if lower.starts_with("ssid") && !lower.starts_with("bssid") {
            if let Some((_, val)) = trimmed.split_once(':') {
                let s = val.trim();
                if !s.is_empty() {
                    ssid_found = Some(s.to_string());
                }
            }
        }
    }
    if connected {
        ssid_found
    } else {
        None
    }
}

#[tauri::command]
async fn get_current_wifi_ssid() -> Value {
    #[cfg(windows)]
    {
        let mut cmd = Command::new("netsh");
        cmd.args(["wlan", "show", "interfaces"])
            .stdout(Stdio::piped())
            .stderr(Stdio::null());
        cmd.creation_flags(CREATE_NO_WINDOW);
        if let Ok(Ok(out)) = tokio::time::timeout(Duration::from_secs(2), cmd.output()).await {
            if out.status.success() {
                let text = String::from_utf8_lossy(&out.stdout);
                if let Some(ssid) = parse_windows_netsh_ssid(&text) {
                    return json!({ "ssid": ssid, "connected": true });
                }
            }
        }
    }
    json!({ "ssid": "", "connected": false })
}

pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_opener::init())
        .manage(TaskManager::default())
        .setup(|app| {
            // Safety fallback: ensure the window always becomes visible even if frontend init is delayed
            if let Some(win) = app.get_webview_window("main") {
                std::thread::spawn(move || {
                    std::thread::sleep(Duration::from_millis(1500));
                    if !win.is_visible().unwrap_or(true) {
                        let _ = win.maximize();
                        let _ = win.show();
                        let _ = win.set_focus();
                    }
                });
            }
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            check_environment,
            scan_lan_boards,
            run_bridge_job,
            cancel_job,
            open_code_editor,
            check_ip_conflict,
            get_current_wifi_ssid,
            show_main_window
        ])
        .run(tauri::generate_context!())
        .expect("error while running PTC SmartVoice Remote application");
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn safety_guard_blocks_protected_ip_on_all_mutating_ops() {
        for op in [
            "batch_repoint_nodes",
            "esp32_direct_config",
            "esp32_flash_usb",
            "ssh_auto_setup_child",
            "rename_node",
            "delete_node",
        ] {
            let p1 = json!({ "master_host": "192.168.100.254" });
            assert!(assert_rust_safety_guard(op, &p1).is_err(), "op {} should block master_host", op);

            let p2 = json!({ "master_url": "http://192.168.100.254:8000" });
            assert!(assert_rust_safety_guard(op, &p2).is_err(), "op {} should block master_url", op);

            let p3 = json!({ "base_url": "http://192.168.100.254:8000/api" });
            assert!(assert_rust_safety_guard(op, &p3).is_err(), "op {} should block base_url", op);

            let safe = json!({ "master_host": "192.168.1.142", "base_url": "http://192.168.1.142:8000" });
            assert!(assert_rust_safety_guard(op, &safe).is_ok(), "op {} should allow 192.168.1.142", op);
        }
    }

    #[test]
    fn parse_http_url_and_chunked_decoder_work() {
        let (h, p, pref) = parse_http_url("http://192.168.1.142:8000/", 8000).unwrap();
        assert_eq!(h, "192.168.1.142");
        assert_eq!(p, 8000);
        assert_eq!(pref, "");

        assert_eq!(
            parse_http_url("https://ptc.ts.net", 8000).unwrap_err(),
            "USE_PYTHON_HTTPS"
        );

        let chunked = b"7\r\n{\"ok\": \r\n5\r\ntrue}\r\n0\r\n\r\n";
        assert_eq!(decode_chunked_body(chunked), b"{\"ok\": true}");

        assert_eq!(percent_encode_segment("zone 1/ทดสอบ"), "zone%201%2F%E0%B8%97%E0%B8%94%E0%B8%AA%E0%B8%AD%E0%B8%9A");
    }

    #[test]
    fn tailscale_cgnat_detection_excludes_100_64_range() {
        assert!(is_tailscale_cgnat(Ipv4Addr::new(100, 64, 0, 1)));
        assert!(is_tailscale_cgnat(Ipv4Addr::new(100, 100, 50, 2)));
        assert!(!is_tailscale_cgnat(Ipv4Addr::new(192, 168, 1, 142)));
        assert!(is_private_lan_ipv4(Ipv4Addr::new(192, 168, 1, 142)));
        assert!(!is_private_lan_ipv4(Ipv4Addr::new(100, 100, 50, 2)));
    }

    #[tokio::test]
    async fn native_http_json_stops_at_content_length_on_keep_alive() {
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();

        let server = tokio::spawn(async move {
            let (mut socket, _) = listener.accept().await.unwrap();
            let mut req_buf = [0u8; 1024];
            let _ = socket.read(&mut req_buf).await;
            let body = r#"{"ok":true}"#;
            let resp = format!(
                "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: keep-alive\r\nContent-Length: {}\r\n\r\n{}",
                body.len(),
                body
            );
            socket.write_all(resp.as_bytes()).await.unwrap();
            socket.flush().await.unwrap();
            // Intentionally hold connection open to verify client does NOT wait for EOF
            tokio::time::sleep(Duration::from_secs(5)).await;
        });

        let started = std::time::Instant::now();
        let res = native_http_json("127.0.0.1", port, "GET", "/api/health", &[], None, 1500)
            .await
            .unwrap();
        let elapsed = started.elapsed();

        assert_eq!(res.get("ok").and_then(|v| v.as_bool()), Some(true));
        assert!(
            elapsed < Duration::from_millis(500),
            "native_http_json took {:?} instead of stopping at Content-Length",
            elapsed
        );
        server.abort();
    }

    #[test]
    fn arp_parser_and_protected_ip_conflict_guard_work() {
        let sample = "\nInterface: 192.168.1.100 --- 0x7\n  Internet Address      Physical Address      Type\n  192.168.1.142         02-42-ac-11-00-02     dynamic\n  192.168.1.255         ff-ff-ff-ff-ff-ff     static\n";
        assert_eq!(
            parse_arp_table_for_ip(sample, "192.168.1.142"),
            Some("02:42:AC:11:00:02".to_string())
        );
        assert_eq!(parse_arp_table_for_ip(sample, "192.168.1.255"), None);
        assert_eq!(parse_arp_table_for_ip(sample, "192.168.1.200"), None);
        assert!(is_ping_reply_alive("Reply from 192.168.1.142: bytes=32 time=2ms TTL=64"));
        assert!(!is_ping_reply_alive("Reply from 192.168.1.100: Destination host unreachable."));
        assert!(!is_ping_reply_alive("Request timed out."));
    }

    #[tokio::test]
    async fn exclusive_job_lock_blocks_duplicate_and_releases_on_drop() {
        let tm = TaskManager::default();
        let g1 = try_acquire_exclusive_slot(&tm, "esp32_flash_usb", "job-1")
            .await
            .unwrap();
        assert!(g1.is_some());

        let dup = try_acquire_exclusive_slot(&tm, "esp32_flash_usb", "job-2").await;
        assert!(dup.is_err());

        // Non-exclusive ops are never blocked
        let non_ex = try_acquire_exclusive_slot(&tm, "fetch_nodes", "job-3")
            .await
            .unwrap();
        assert!(non_ex.is_none());

        drop(g1);
        let g2 = try_acquire_exclusive_slot(&tm, "esp32_flash_usb", "job-4")
            .await
            .unwrap();
        assert!(g2.is_some());

        // OTA ops must also acquire exclusive lock
        let ota1 = try_acquire_exclusive_slot(&tm, "esp32_ota_update", "ota-1")
            .await
            .unwrap();
        assert!(ota1.is_some());
        let ota2 = try_acquire_exclusive_slot(&tm, "esp32_ota_fleet_update", "ota-2").await;
        assert!(ota2.is_err());
        drop(ota1);
    }

    #[test]
    fn rust_safety_guard_blocks_protected_ip_inside_targets_array() {
        let bad = json!({
            "targets": [
                {"ip": "192.168.102.151"},
                {"ip": "http://192.168.100.254:8081"}
            ]
        });
        assert!(assert_rust_safety_guard("esp32_ota_fleet_update", &bad).is_err());

        let ok = json!({
            "targets": [
                {"ip": "192.168.102.151"},
                {"ip": "192.168.102.152"}
            ]
        });
        assert!(assert_rust_safety_guard("esp32_ota_fleet_update", &ok).is_ok());
    }

    #[test]
    fn scan_covers_the_whole_network_but_never_the_protected_board() {
        let ip = Ipv4Addr::new(192, 168, 253, 172);
        let thai = "   IPv4 Address. . . : 100.64.0.1\r\n   Subnet Mask . . . : 255.255.255.255\r\n\r\n   ที่อยู่ IPv4. . . : 192.168.101.172(Preferred)\r\n   ซับเน็ตมาสก์ . . : 255.255.252.0\r\n";
        let mask = parse_ipconfig_mask(thai, ip).unwrap();
        assert_eq!(mask, Ipv4Addr::new(255, 255, 252, 0));
        assert_eq!(parse_ipconfig_mask("nothing here", ip), None);
        let all = scan_targets(ip, mask);
        assert!(all.contains(&Ipv4Addr::new(192, 168, 254, 98)) && all.contains(&Ipv4Addr::new(192, 168, 254, 10)));
        assert!(!all.contains(&ip) && !all.contains(&Ipv4Addr::new(192, 168, 252, 254)));
        assert_eq!(all.len(), 1020);
        assert_eq!(scan_targets(Ipv4Addr::new(10, 0, 0, 5), Ipv4Addr::new(255, 0, 0, 0)).len(), 1021);
        assert_eq!(scan_targets(Ipv4Addr::new(192, 168, 1, 5), Ipv4Addr::new(255, 255, 255, 0)).len(), 253);
    }

    #[test]
    fn parse_windows_netsh_ssid_and_wifi_profiles_safety_guard_work() {
        let sample_home = "\n    Name                   : Wi-Fi\n    State                  : connected\n    SSID                   : HOME_WIFI_5GHz\n    AP BSSID               : aa:bb:cc:f4:62:d8\n";
        assert_eq!(parse_windows_netsh_ssid(sample_home), Some("HOME_WIFI_5GHz".to_string()));

        let sample_disc = "\n    State                  : disconnected\n    SSID                   : HOME_WIFI_5GHz\n";
        assert_eq!(parse_windows_netsh_ssid(sample_disc), None);

        let bad_profiles = json!({
            "wifi_mode": "auto",
            "wifi_profiles": [
                {"ssid": "HOME_WIFI_2.4GHz", "master_host": "192.168.1.142"},
                {"ssid": "SITE_WIFI", "master_host": "http://192.168.100.254:8000"}
            ]
        });
        assert!(assert_rust_safety_guard("esp32_set_wifi_mode", &bad_profiles).is_err());

        let good_profiles = json!({
            "wifi_mode": "auto",
            "wifi_profiles": [
                {"ssid": "HOME_WIFI_2.4GHz", "master_host": "192.168.1.142"},
                {"ssid": "SITE_WIFI", "master_host": "192.168.102.98"}
            ]
        });
        assert!(assert_rust_safety_guard("esp32_set_wifi_mode", &good_profiles).is_ok());
    }
}

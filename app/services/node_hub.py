import asyncio
from datetime import datetime
import math
import time
from typing import Any

from app.db import database

HEARTBEAT_DB_FLUSH_INTERVAL_SEC: float = 900.0  # 15 minutes
ID_CONFLICT_HOLD_SECONDS: float = 90.0  # Keep conflict flag visible across reconnect flaps


class NodeHub:
    def __init__(
        self,
        send_timeout: float = 2.0,
        summary_ttl: float = 10.0,
        heartbeat_flush_interval: float = HEARTBEAT_DB_FLUSH_INTERVAL_SEC,
    ) -> None:
        self._connections: dict[str, Any] = {}
        self._metadata: dict[str, dict[str, Any]] = {}
        self._node_states: dict[str, str] = {}
        self._last_error_at: dict[str, float] = {}
        self._live_telemetry: dict[str, dict[str, Any]] = {}
        self._last_db_flush: dict[str, tuple[float, dict[str, Any]]] = {}
        self._known_macs: dict[str, str] = {}
        self._known_ips: dict[str, str] = {}
        self._ws_replaced_at: dict[str, float] = {}
        self._id_conflicts: dict[str, dict[str, Any]] = {}
        self._conflict_upsert_ts: dict[str, float] = {}
        self._active_jobs: dict[str, dict[str, Any]] = {}
        self._job_events: dict[str, asyncio.Event] = {}
        self._send_timeout = float(send_timeout)
        self._summary_ttl = float(summary_ttl)
        self._heartbeat_flush_interval = float(heartbeat_flush_interval)
        self._cached_db_node_ids: set[str] | None = None
        self._cache_expires_at: float = 0.0

    def get_live_telemetry(self, node_id: str) -> dict[str, Any] | None:
        data = self._live_telemetry.get(node_id)
        return dict(data) if data is not None else None

    def get_metadata(self, node_id: str) -> dict[str, Any] | None:
        """What the board said about itself when it last registered."""
        data = self._metadata.get(node_id)
        return dict(data) if data is not None else None

    def get_ip_conflicts(self, node_id: str, ip: str) -> list[str]:
        """Return list of other node_ids currently sharing the same non-empty LAN IP."""
        clean_ip = str(ip or "").strip()
        if not clean_ip or clean_ip in ("0.0.0.0", "127.0.0.1", "-"):
            return []
        my_mac = self._known_macs.get(node_id, "")
        conflicts: list[str] = []
        for other_id, other_ip in self._known_ips.items():
            if other_id == node_id or other_ip != clean_ip:
                continue
            other_mac = self._known_macs.get(other_id, "")
            # Same MAC with different node_id is a rename/re-flash, not two boards fighting for an IP
            if my_mac and other_mac and my_mac == other_mac:
                continue
            conflicts.append(other_id)
        return sorted(conflicts)

    def merge_live_node(self, entry: dict[str, Any]) -> dict[str, Any]:
        """Merge latest in-memory heartbeat telemetry and conflict state into a node dict."""
        nid = str(entry.get("node_id") or "")
        live = self._live_telemetry.get(nid)
        conflict = self._id_conflicts.get(nid)
        known_mac = self._known_macs.get(nid)
        effective_ip = str((live.get("ip") if live and live.get("ip") else entry.get("ip")) or "").strip()
        ip_conflicts = self.get_ip_conflicts(nid, effective_ip)
        if not live and not conflict and not known_mac and not ip_conflicts:
            return entry
        merged = dict(entry)
        if live:
            for field in ("state", "relay_state", "cpu_temp", "disk_free_mb", "last_seen"):
                if live.get(field) is not None:
                    merged[field] = live[field]
            if live.get("ip"):
                merged["ip"] = live["ip"]
            if live.get("volume") is not None:
                merged["volume"] = live["volume"]
            if live.get("fw_version"):
                merged["fw_version"] = live["fw_version"]
        if known_mac and not merged.get("mac"):
            merged["mac"] = known_mac
        if conflict:
            merged["id_conflict"] = True
            merged["conflict_mac"] = conflict.get("conflict_mac", "")
            if conflict.get("conflict_ip"):
                merged["conflict_ip"] = conflict.get("conflict_ip", "")
            if conflict.get("conflict_ips"):
                merged["conflict_ips"] = list(conflict.get("conflict_ips", []))
        if ip_conflicts:
            merged["ip_conflict"] = True
            merged["conflict_ip_nodes"] = ip_conflicts
        return merged

    def clear_node_state(self, node_id: str) -> None:
        """Clear all in-memory telemetry, MAC tracking, and conflict flags for a removed/renamed node."""
        self._known_macs.pop(node_id, None)
        self._known_ips.pop(node_id, None)
        self._ws_replaced_at.pop(node_id, None)
        self._id_conflicts.pop(node_id, None)
        self._conflict_upsert_ts.pop(node_id, None)
        self._live_telemetry.pop(node_id, None)
        self._metadata.pop(node_id, None)
        self._last_db_flush.pop(node_id, None)
        self.invalidate_nodes_cache()

    def invalidate_nodes_cache(self) -> None:
        self._cache_expires_at = 0.0

    def get_nodes_summary(self, now: float | None = None) -> dict[str, int]:
        ts = time.monotonic() if now is None else float(now)
        if self._cached_db_node_ids is None or ts >= self._cache_expires_at:
            rows = database.list_nodes()
            self._cached_db_node_ids = {str(r["node_id"]) for r in rows}
            self._cache_expires_at = ts + self._summary_ttl
        online_ids = set(self._connections.keys())
        total_ids = self._cached_db_node_ids | online_ids
        return {"online": len(online_ids), "total": len(total_ids)}

    async def connect(self, node_id: str, websocket: Any) -> None:
        old_ws = self._connections.get(node_id)
        if old_ws is not None and old_ws is not websocket:
            self._ws_replaced_at[node_id] = time.monotonic()
            try:
                await asyncio.wait_for(old_ws.close(code=4001), timeout=1.0)
            except Exception:
                pass
        self._connections[node_id] = websocket
        self._node_states[node_id] = "ONLINE"
        # A freshly (re)connected node is no longer playing a pre-disconnect broadcast job
        self._mark_node_finished_in_jobs(node_id)
        # Force next heartbeat to persist online transition if needed
        self._last_db_flush.pop(node_id, None)

    def disconnect(self, node_id: str, websocket: Any) -> bool:
        if self._connections.get(node_id) is websocket:
            self._connections.pop(node_id, None)
            self._node_states.pop(node_id, None)
            self._last_db_flush.pop(node_id, None)
            self._mark_node_finished_in_jobs(node_id)
            return True
        return False

    def get_online_node_ids(self) -> list[str]:
        return sorted(self._connections.keys())

    def has_active_broadcast(self) -> bool:
        """Return True if any online child node is currently pre-warming or broadcasting."""
        now = time.monotonic()
        stale_job_ids = [
            jid for jid, info in self._active_jobs.items()
            if now >= float(info.get("expires_at", 0.0)) or not info.get("pending_nodes")
        ]
        for jid in stale_job_ids:
            self._active_jobs.pop(jid, None)
            ev = self._job_events.pop(jid, None)
            if ev:
                ev.set()
        if self._active_jobs:
            return True
        for nid in self._connections:
            st = (self._node_states.get(nid) or "").upper()
            if st in ("PRE_WARMING", "BROADCASTING"):
                return True
        return False

    def register_dispatched_job(
        self,
        job_id: str,
        node_ids: list[str],
        expected_duration_sec: float = 0.0,
    ) -> asyncio.Event:
        """Track a dispatched broadcast job across child nodes for anti-collision and completion wait."""
        clean_nodes = {nid for nid in node_ids if nid in self._connections}
        ev = asyncio.Event()
        if not clean_nodes:
            ev.set()
            return ev
        # Allow generous safety margin (duration + 180s) for long audio + prewarm + network jitter
        ttl = max(30.0, float(expected_duration_sec) + 180.0)
        self._active_jobs[job_id] = {
            "pending_nodes": clean_nodes,
            "active_seen": set(),
            "started_at": time.monotonic(),
            "expires_at": time.monotonic() + ttl,
        }
        self._job_events[job_id] = ev
        for nid in clean_nodes:
            self._node_states[nid] = "BROADCASTING"
        return ev

    def _mark_node_finished_in_jobs(self, node_id: str, job_id: str = "") -> None:
        targets = [job_id] if job_id and job_id in self._active_jobs else list(self._active_jobs.keys())
        for jid in targets:
            info = self._active_jobs.get(jid)
            if not info:
                continue
            pending: set[str] = info["pending_nodes"]
            pending.discard(node_id)
            if not pending:
                self._active_jobs.pop(jid, None)
                ev = self._job_events.pop(jid, None)
                if ev:
                    ev.set()

    def nodes_failed_since(self, started: float) -> list[str]:
        """Boards that reported they could not play since this monotonic time."""
        return sorted(nid for nid, at in self._last_error_at.items() if at >= started)

    def clear_active_jobs(self) -> None:
        """Immediately release all tracked jobs (e.g., on Emergency Stop)."""
        self._active_jobs.clear()
        for ev in list(self._job_events.values()):
            ev.set()
        self._job_events.clear()
        for nid in list(self._node_states.keys()):
            if self._node_states[nid] in ("PRE_WARMING", "BROADCASTING"):
                self._node_states[nid] = "STANDBY"

    def handle_node_event(self, node_id: str, event: str, payload: dict[str, Any]) -> None:
        """Update live broadcast state when a child node reports playback_done, stopped, or error."""
        ev_name = (event or "").strip().lower()
        job_id = str(payload.get("job_id") or "").strip()
        if ev_name == "error":
            self._last_error_at[node_id] = time.monotonic()
        if ev_name in ("playback_done", "stopped", "error"):
            self._node_states[node_id] = "STANDBY"
            self._mark_node_finished_in_jobs(node_id, job_id=job_id)

    def handle_register(self, node_id: str, payload: dict[str, Any], client_ip: str = "") -> dict[str, Any]:
        name = str(payload.get("name") or node_id)
        gpio_pin = str(payload.get("gpio_pin") or "PA20")
        ip = str(payload.get("ip") or client_ip or "")
        app_version = str(payload.get("app_version") or "")
        fw_version = str(payload.get("fw_version") or "").strip()
        mac = str(payload.get("mac") or "").strip().upper()
        cached_hashes = payload.get("cached_hashes")
        capabilities = payload.get("capabilities")
        prev_mac = self._known_macs.get(node_id, "")
        prev_ip = self._known_ips.get(node_id, "")
        if not prev_mac or not prev_ip:
            try:
                existing = next((r for r in database.list_nodes() if r["node_id"] == node_id), None)
                if existing:
                    if not prev_mac and existing.get("mac"):
                        prev_mac = str(existing["mac"]).strip().upper()
                        self._known_macs[node_id] = prev_mac
                    if not prev_ip and existing.get("ip"):
                        db_ip = str(existing["ip"]).strip()
                        if db_ip and db_ip not in ("0.0.0.0", "127.0.0.1"):
                            prev_ip = db_ip
            except Exception:
                pass
        now_m = time.monotonic()
        clean_ip = ip if ip not in ("0.0.0.0", "127.0.0.1") else ""
        recently_kicked = (now_m - self._ws_replaced_at.get(node_id, -999.0)) <= 60.0
        mac_conflict = bool(mac and prev_mac and mac != prev_mac)
        # Legacy boards without MAC (or mixed legacy+new boards) can still collide on node_id from different LAN IPs
        ip_kick_conflict = bool(
            (not mac or not prev_mac)
            and clean_ip
            and prev_ip
            and clean_ip != prev_ip
            and recently_kicked
        )
        is_conflict = mac_conflict or ip_kick_conflict
        if is_conflict:
            conflict_ips = sorted({x for x in (prev_ip, clean_ip) if x})
            self._id_conflicts[node_id] = {
                "id_conflict": True,
                "conflict_mac": prev_mac,
                "current_mac": mac,
                "conflict_ip": prev_ip if prev_ip != clean_ip else "",
                "current_ip": clean_ip,
                "conflict_ips": conflict_ips,
                "detected_at": datetime.now().isoformat(),
                "detected_at_mono": now_m,
            }
        elif mac or clean_ip:
            existing_conflict = self._id_conflicts.get(node_id)
            if existing_conflict:
                age = now_m - float(existing_conflict.get("detected_at_mono", 0.0))
                if age >= ID_CONFLICT_HOLD_SECONDS:
                    self._id_conflicts.pop(node_id, None)
        if not is_conflict:
            if mac:
                self._known_macs[node_id] = mac
            if clean_ip:
                self._known_ips[node_id] = clean_ip
        self._node_states[node_id] = "STANDBY"
        self._metadata[node_id] = {
            "cached_hashes": list(cached_hashes) if isinstance(cached_hashes, list) else [],
            "gpio_pin": gpio_pin,
            "ip": ip,
            "mac": mac,
            "fw_version": fw_version,
            "app_version": app_version,
            "capabilities": list(capabilities) if isinstance(capabilities, list) else None,
        }
        if is_conflict:
            return {
                "node_id": node_id,
                "name": name,
                "ip": prev_ip or ip,
                "mac": prev_mac or mac,
                "id_conflict": True,
                "conflict_ip": prev_ip if prev_ip != clean_ip else "",
            }
        row = database.upsert_node(
            node_id=node_id,
            name=name,
            gpio_pin=gpio_pin,
            ip=ip,
            app_version=app_version,
            mac=mac,
            fw_version=fw_version,
        )
        self.invalidate_nodes_cache()
        return row

    @staticmethod
    def _safe_int(val: Any, default: int | None = None) -> int | None:
        if val is None or isinstance(val, bool):
            return int(val) if isinstance(val, bool) else default
        try:
            f = float(val)
            if math.isnan(f) or math.isinf(f):
                return default
            return int(f)
        except (ValueError, TypeError):
            return default

    @staticmethod
    def _safe_float(val: Any, default: float | None = None) -> float | None:
        if val is None or isinstance(val, bool):
            return default
        try:
            f = float(val)
            if math.isnan(f) or math.isinf(f):
                return default
            return f
        except (ValueError, TypeError):
            return default

    def handle_heartbeat(self, node_id: str, payload: dict[str, Any], client_ip: str = "") -> None:
        state = str(payload.get("state") or "STANDBY")
        relay_state = 1 if (self._safe_int(payload.get("relay"), 0) or 0) else 0
        cpu_temp = payload.get("cpu_temp")
        disk_free_mb = payload.get("disk_free_mb")
        ip = str(payload.get("ip") or client_ip or "")
        vol = payload.get("volume")
        fw_version = str(payload.get("fw_version") or "").strip()
        state_up = state.upper()
        self._node_states[node_id] = state_up
        now_m = time.monotonic()
        if state_up in ("PRE_WARMING", "BROADCASTING"):
            for info in self._active_jobs.values():
                if node_id in info["pending_nodes"]:
                    info.setdefault("active_seen", set()).add(node_id)
        elif state_up == "STANDBY":
            # Guard against in-flight STANDBY heartbeats arriving right after play_now dispatch:
            # only treat STANDBY heartbeat as job completion if node already reported active playback
            # OR a 12s grace window has elapsed since dispatch.
            for jid in list(self._active_jobs.keys()):
                info = self._active_jobs.get(jid)
                if not info or node_id not in info["pending_nodes"]:
                    continue
                seen_active = node_id in info.get("active_seen", set())
                elapsed = now_m - float(info.get("started_at", now_m))
                if seen_active or elapsed >= 12.0:
                    self._mark_node_finished_in_jobs(node_id, job_id=jid)
        cpu_temp_val = self._safe_float(cpu_temp, None)
        disk_free_val = self._safe_int(disk_free_mb, None)
        raw_vol = self._safe_int(vol, None)
        vol_val = max(0, min(100, raw_vol)) if raw_vol is not None else None
        is_online = node_id in self._connections
        now_iso = datetime.now().isoformat()

        # Always keep latest telemetry in RAM (zero SD card writes)
        if ip and ip not in ("0.0.0.0", "127.0.0.1"):
            self._known_ips[node_id] = ip
        prev_fw = (self._live_telemetry.get(node_id) or {}).get("fw_version") or (self._metadata.get(node_id) or {}).get("fw_version") or ""
        effective_fw = fw_version or prev_fw
        self._live_telemetry[node_id] = {
            "state": state,
            "relay_state": relay_state,
            "cpu_temp": cpu_temp_val,
            "disk_free_mb": disk_free_val,
            "ip": ip,
            "volume": vol_val,
            "fw_version": effective_fw,
            "online": is_online,
            "last_seen": now_iso,
        }

        # Flush to SQLite ONLY when significant fields change or 15-min interval elapses
        sig_snapshot = {
            "ip": ip,
            "volume": vol_val,
            "relay_state": relay_state,
            "fw_version": effective_fw,
            "online": is_online,
        }
        last_entry = self._last_db_flush.get(node_id)
        should_flush = (
            last_entry is None
            or last_entry[1] != sig_snapshot
            or (now_m - last_entry[0]) >= self._heartbeat_flush_interval
        )
        if should_flush:
            database.update_node_heartbeat(
                node_id=node_id,
                state=state,
                relay_state=relay_state,
                cpu_temp=cpu_temp_val,
                disk_free_mb=disk_free_val,
                ip=ip,
                volume=vol_val,
                fw_version=effective_fw,
            )
            self._last_db_flush[node_id] = (now_m, sig_snapshot)

    async def dispatch_command(
        self,
        payload: dict[str, Any],
        target_node_ids: list[str] | None = None,
    ) -> dict[str, bool]:
        if target_node_ids is None:
            targets = list(self._connections.items())
        else:
            targets = [
                (nid, self._connections[nid])
                for nid in target_node_ids
                if nid in self._connections
            ]
        if not targets:
            return {}

        async def _send_one(nid: str, ws: Any) -> tuple[str, bool]:
            try:
                await asyncio.wait_for(ws.send_json(payload), timeout=self._send_timeout)
                return nid, True
            except Exception:
                self.disconnect(nid, ws)
                return nid, False

        results = await asyncio.gather(
            *(_send_one(nid, ws) for nid, ws in targets),
            return_exceptions=False,
        )
        return dict(results)

    async def dispatch_emergency_stop(self, epoch: int) -> dict[str, bool]:
        self.clear_active_jobs()
        return await self.dispatch_command({"cmd": "emergency_stop", "epoch": int(epoch)})


_node_hub_singleton: NodeHub | None = None


def get_node_hub() -> NodeHub:
    global _node_hub_singleton
    if _node_hub_singleton is None:
        _node_hub_singleton = NodeHub()
    return _node_hub_singleton

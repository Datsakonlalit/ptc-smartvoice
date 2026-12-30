from app.db import database


def test_nodes_crud_and_heartbeat(tmp_path):
    db = tmp_path / "test_nodes.db"
    database.init_db(db)

    node = database.upsert_node("zone-1", "Building 1", gpio_pin="PA20", ip="100.64.0.11", app_version="3.0", db_path=db)
    assert node["node_id"] == "zone-1"
    assert node["name"] == "Building 1"
    assert node["gpio_pin"] == "PA20"
    assert node["enabled"] == 1

    updated = database.upsert_node("zone-1", "Building 1 Main", gpio_pin="PA6", ip="100.64.0.12", app_version="3.1", db_path=db)
    assert updated["name"] == "Building 1 Main"
    assert updated["gpio_pin"] == "PA6"
    assert updated["ip"] == "100.64.0.12"
    assert updated["app_version"] == "3.1"

    database.update_node_heartbeat("zone-1", "STANDBY", 0, 45.5, 4000, ip="100.64.0.12", db_path=db)
    rows = database.list_nodes(db_path=db)
    assert len(rows) == 1
    assert rows[0]["state"] == "STANDBY"
    assert rows[0]["relay_state"] == 0
    assert rows[0]["cpu_temp"] == 45.5
    assert rows[0]["disk_free_mb"] == 4000
    assert rows[0]["last_seen"] is not None

    assert database.set_node_enabled("zone-1", False, db_path=db) is True
    assert database.list_nodes(db_path=db)[0]["enabled"] == 0
    assert database.set_node_enabled("missing-node", True, db_path=db) is False

    assert database.delete_node("zone-1", db_path=db) is True
    assert database.list_nodes(db_path=db) == []
    assert database.delete_node("zone-1", db_path=db) is False


def test_set_node_name_and_preserve_on_reconnect(tmp_path):
    db = tmp_path / "test_rename.db"
    database.init_db(db)

    database.upsert_node("zone-test", "Zone Test", gpio_pin="PA20", ip="192.168.102.98", db_path=db)
    assert database.set_node_name("zone-test", "อาคารแผนกคอมพิวเตอร์", db_path=db) is True
    assert database.list_nodes(db_path=db)[0]["name"] == "อาคารแผนกคอมพิวเตอร์"

    # Reconnect with original board name must NOT overwrite admin's custom name
    reconnected = database.upsert_node("zone-test", "Zone Test", gpio_pin="PA20", ip="192.168.102.98", db_path=db)
    assert reconnected["name"] == "อาคารแผนกคอมพิวเตอร์"

    assert database.set_node_name("missing-node", "โซนใหม่", db_path=db) is False

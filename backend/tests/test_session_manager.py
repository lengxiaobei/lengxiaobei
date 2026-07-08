from backend.core.session import SessionManager


def test_new_session_uses_product_title_not_generated_id():
    manager = SessionManager()

    session = manager.create_session("")

    assert session.name == "新对话"
    assert not session.name.startswith("session-")


def test_list_sessions_projects_legacy_generated_names_to_product_title():
    manager = SessionManager()
    session = manager.create_session("real work")
    manager.rename_session(session.id, "session-deadbe")

    rows = manager.list_sessions()

    assert rows[0]["id"] == session.id
    assert rows[0]["name"] == "新对话"


def test_get_or_create_reuses_active_session_when_no_id_is_given():
    manager = SessionManager()

    first = manager.get_or_create()
    manager.add_message(first.id, "user", "第一句")
    second = manager.get_or_create()

    assert second.id == first.id
    assert len(manager.list_sessions()) == 1
    assert manager.get_messages(second.id) == [{"role": "user", "content": "第一句"}]


def test_list_sessions_marks_only_selected_session_active():
    manager = SessionManager()

    first = manager.create_session("first")
    second = manager.create_session("second")
    manager.add_message(first.id, "user", "近期更新但不是选中会话")
    manager.set_active(second.id)

    rows = manager.list_sessions()
    active = [row for row in rows if row["is_active"]]

    assert [row["id"] for row in active] == [second.id]


def test_archive_session_hides_without_deleting_history():
    manager = SessionManager()

    first = manager.create_session("first")
    second = manager.create_session("second")
    manager.add_message(first.id, "user", "第一段上下文")
    manager.set_active(first.id)

    assert manager.archive_session(first.id) is True

    visible = manager.list_sessions()
    archived = manager.list_sessions(include_archived=True)

    assert first.id not in {row["id"] for row in visible}
    assert first.id in {row["id"] for row in archived if row["archived"]}
    assert manager.get_messages(first.id) == [{"role": "user", "content": "第一段上下文"}]
    assert manager.get_stats()["active_session"] == second.id

    assert manager.archive_session(first.id, archived=False) is True
    assert first.id in {row["id"] for row in manager.list_sessions()}

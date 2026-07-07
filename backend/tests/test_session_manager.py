from backend.core.session import SessionManager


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

from backend.core.session import SessionManager


def test_get_or_create_reuses_active_session_when_no_id_is_given():
    manager = SessionManager()

    first = manager.get_or_create()
    manager.add_message(first.id, "user", "第一句")
    second = manager.get_or_create()

    assert second.id == first.id
    assert len(manager.list_sessions()) == 1
    assert manager.get_messages(second.id) == [{"role": "user", "content": "第一句"}]

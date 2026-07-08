from backend.core.code_request_signals import looks_like_static_intent_cleanup_request


def test_static_intent_cleanup_signal_matches_cleanup_requests():
    samples = (
        "所以进行静态意图清理工作",
        "收敛意图路由，别再堆 deterministic intent",
        "remove static intent cleanup debt",
    )

    for text in samples:
        assert looks_like_static_intent_cleanup_request(text), text


def test_static_intent_cleanup_signal_does_not_match_design_opinion():
    samples = (
        "智能体的设计上我感觉静态意图是最大的问题",
        "deterministic intent can be useful for system control",
        "你怎么看意图路由这个设计",
    )

    for text in samples:
        assert not looks_like_static_intent_cleanup_request(text), text

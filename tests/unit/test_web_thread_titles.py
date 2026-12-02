import pytest

from stellarweaver.web.thread_titles import conversation_title


def test_prefers_compact_workbench_task_over_intro_and_examples() -> None:
    prompt = (
        "我想在web工作台上面当一次会话任务跑完之后加一个hook用于更新并存储会话名称，大概10个字左右。"
        "下面是几个示例。\n```text\n修复挂起状态测试\n```\n只在web工作台相关应用这个功能"
    )
    assert conversation_title(prompt) == "更新并存储会话名称"
    assert (
        conversation_title("背景：登录连续失败。\n任务：请帮我修复登录失败后重试的逻辑，谢谢。")
        == "修复登录失败重试"
    )


@pytest.mark.parametrize(
    "prompt", ["请继续吧！", "麻烦你再看看。", "read previous answer", "Please go ahead."]
)
def test_generic_continuation_does_not_supply_a_new_title(prompt: str) -> None:
    assert conversation_title(prompt) is None


def test_drops_urls_credentials_and_paths_but_preserves_subject_words() -> None:
    prompt = (
        "https://alice:private@example.net/hidden\nAPI_KEY=sk-proj-secret-key-test-value\n"
        "--password my-password\nC:\\Users\\someuser\\private-project\n请检查 Token 过期问题。"
    )
    assert conversation_title(prompt) == "检查 Token 过期问题"
    assert conversation_title("https://secret.example.net\n密码是 abcdefgh123456") is None
    assert conversation_title("postgresql+psycopg://user:private@localhost:5432/db") is None
    assert (
        conversation_title("Please fix password reset in the workbench")
        == "fix password reset in workbench"
    )
    assert conversation_title("排查 /api 登录") == "排查 /api 登录"


def test_trims_whole_latin_terms_and_limits_chinese_width() -> None:
    title = conversation_title("检查用户登录失败之后工作台同时显示多条重复记录")
    assert title is not None and title.startswith("检查用户登录失败") and len(title) <= 12
    assert (
        conversation_title("Please diagnose the PostgreSQL connection pool timeout")
        == "diagnose PostgreSQL connection"
    )

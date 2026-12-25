import pytest

from infrastructure import config


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("AWS_ACCOUNT_ID", "123456789012")
    monkeypatch.setenv("AWS_REGION", "eu-central-1")
    return monkeypatch


@pytest.mark.parametrize(
    ("stage", "suffix"),
    [(None, "Dev"), ("", "Dev"), ("dev", "Dev"), ("prod", "Prod")],
)
def test_the_stage_names_the_stacks(env, stage, suffix):
    if stage is None:
        env.delenv("AWS_STAGE", raising=False)
    else:
        env.setenv("AWS_STAGE", stage)

    loaded = config.{{ cookiecutter.class_prefix }}Config.from_env()
    assert loaded.stack_name() == f"{config.STACK_PREFIX}Stack-{suffix}"
    assert loaded.stack_name("Auth") == f"{config.STACK_PREFIX}AuthStack-{suffix}"


@pytest.mark.parametrize("stage", ["Prod", "production", "test"])
def test_an_unknown_stage_is_refused(env, stage):
    env.setenv("AWS_STAGE", stage)

    with pytest.raises(ValueError, match="AWS_STAGE"):
        config.{{ cookiecutter.class_prefix }}Config.from_env()

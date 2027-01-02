"""Local QQ binding for isolated outbox tests."""
from models import Confidence, Notification, TurnState
from notifier import DeliverySettings, save_delivery_settings


def bind(root, user='alice', *, app='12345678', sandbox=False, secret='dummy'):
    config = root / 'gateway.toml'
    config.write_text(
        '[[projects]]\nname="codex-qq"\n[[projects.platforms]]\ntype="qqbot"\n'
        '[projects.platforms.options]\n'
        f'app_id="{app}"\napp_secret="{secret}"\nsandbox={str(sandbox).lower()}\n'
        f'allow_from="{user}"\n', encoding='utf-8')
    save_delivery_settings(root / 'settings.json', DeliverySettings(
        mode='cc-connect', project='codex-qq', session='qqbot:' + user,
        config_path=str(config), data_dir=str(root / 'gateway')))


class FakeSender:
    def __init__(self, success: bool = True) -> None:
        self.success = success
        self.messages: list[str] = []

    def send(self, message: str) -> tuple[bool, str]:
        self.messages.append(message)
        return self.success, "ok" if self.success else "offline"


def example_notice() -> Notification:
    return Notification(
        session_id="s",
        turn_id="t",
        state=TurnState.COMPLETED,
        confidence=Confidence.CERTAIN,
        title="【项目】Codex 任务已完成",
        message="完成内容",
        model="gpt-test",
        dedupe_key="s:t:completed",
    )

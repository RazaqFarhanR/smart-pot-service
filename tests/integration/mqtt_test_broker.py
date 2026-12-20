"""Broker MQTT sementara, hanya untuk proses uji integrasi."""
import asyncio
import sys
from pathlib import Path

from amqtt.broker import Broker


async def main() -> None:
    port = int(sys.argv[1])
    config = {"listeners": {"default": {"bind": f"127.0.0.1:{port}"}}}
    if len(sys.argv) > 2:
        from pwdlib import PasswordHash

        passwords = Path(sys.argv[2]) / "test-passwords"
        hasher = PasswordHash.recommended()
        passwords.write_text("\n".join(f"{user}:{hasher.hash('test-password')}"
                                        for user in ("backend", "device")), encoding="utf-8")
        config["plugins"] = {
            "amqtt.plugins.authentication.FileAuthPlugin": {"password_file": str(passwords)},
            "amqtt.plugins.topic_checking.TopicAccessControlListPlugin": {
                "publish_acl": {"backend": ["#"], "device": ["smart_pot/sessions/test/event"]},
                "acl": {"backend": ["#"], "device": ["smart_pot/sessions/test/command"]},
            },
        }
    broker = Broker(config)
    await broker.start()
    try:
        await asyncio.Event().wait()
    finally:
        await broker.shutdown()


if __name__ == "__main__":
    asyncio.run(main())

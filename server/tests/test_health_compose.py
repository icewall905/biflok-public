"""The documented Health switches must reach both containers, or setting them does nothing."""
from pathlib import Path

COMPOSE = Path(__file__).parents[2] / "deploy" / "docker-compose.yml"


def test_the_health_switches_reach_the_api_and_the_worker() -> None:
    text = COMPOSE.read_text(encoding="utf-8")
    for name in ("BIFLOK_HEALTH_DISABLED", "BIFLOK_HEALTH_DRY_RUN", "BIFLOK_PEBBLE_TOKEN"):
        assert text.count(f"{name}: ${{{name}:-}}") == 2

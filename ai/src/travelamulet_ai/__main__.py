"""Run the service: python -m travelamulet_ai"""

import uvicorn

from travelamulet_ai.app import create_app
from travelamulet_ai.logs import setup_logging
from travelamulet_ai.settings import Settings
from travelamulet_ai.telemetry import build_telemetry


def main() -> None:
    settings = Settings()
    setup_logging(settings)
    app = create_app(settings, build_telemetry(settings))
    # log_config=None keeps the JSON logging set up above.
    uvicorn.run(app, host=settings.host, port=settings.port, log_config=None)


if __name__ == "__main__":
    main()

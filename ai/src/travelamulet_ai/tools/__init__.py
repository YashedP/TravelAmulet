"""Climate and travel advisories. docs/tools.md explains them."""

from opentelemetry.metrics import MeterProvider
from opentelemetry.trace import TracerProvider

from travelamulet_ai.daily_usage import connector
from travelamulet_ai.tools.advisory import AdvisoryTool
from travelamulet_ai.tools.climate import ClimateTool, build_http
from travelamulet_ai.tools.settings import ToolSettings
from travelamulet_ai.tools.toolbox import Toolbox

__all__ = ["ToolSettings", "Toolbox", "build_toolbox"]


def build_toolbox(
    settings: ToolSettings, tracer_provider: TracerProvider, meter_provider: MeterProvider
) -> Toolbox:
    # Without DATABASE_URL every call answers "storage_unavailable".
    connect = connector(settings.database_url.get_secret_value())
    climate = ClimateTool(
        connect,
        build_http(settings.climate_timeout_seconds),
        settings.open_meteo_url,
        settings.open_meteo_daily_calls,
    )
    advisory = AdvisoryTool(connect, settings.advisory_stale_hours)
    return Toolbox(climate, advisory, tracer_provider, meter_provider)

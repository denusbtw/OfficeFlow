"""Imports every model module so Base.metadata is complete (Alembic, tests)."""

from app.core import api_tokens as api_token_models  # noqa: F401
from app.core import mailer as mailer_models  # noqa: F401
from app.core import models as core_models  # noqa: F401
from app.core import notifications as notification_models  # noqa: F401
from app.core import outbox as outbox_models  # noqa: F401
from app.core import scheduler as scheduler_models  # noqa: F401
from app.core import telegram as telegram_models  # noqa: F401
from app.core import webhooks as webhook_models  # noqa: F401
from app.modules.booking import models as booking_models  # noqa: F401
from app.modules.events import models as events_models  # noqa: F401
from app.modules.finance import models as finance_models  # noqa: F401
from app.modules.food import models as food_models  # noqa: F401

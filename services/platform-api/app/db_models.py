"""Imports every model module so Base.metadata is complete (Alembic, tests).

Built-in modules are discovered, so adding one does not mean editing this file.
"""

import importlib
import importlib.util
import pkgutil

import app.modules
from app.channels import telegram_booking_cancel as telegram_booking_cancel_models  # noqa: F401
from app.channels import telegram_rsvp_grant as telegram_rsvp_model  # noqa: F401
from app.core import api_tokens as api_token_models  # noqa: F401
from app.core import mailer as mailer_models  # noqa: F401
from app.core import models as core_models  # noqa: F401
from app.core import notifications as notification_models  # noqa: F401
from app.core import outbox as outbox_models  # noqa: F401
from app.core import scheduler as scheduler_models  # noqa: F401
from app.core import telegram as telegram_models  # noqa: F401
from app.core import telegram_ai_jobs as telegram_ai_models  # noqa: F401
from app.core import telegram_profile_grants as telegram_profile_models  # noqa: F401
from app.core import webhooks as webhook_models  # noqa: F401

for _info in pkgutil.iter_modules(app.modules.__path__):
    if _info.ispkg and importlib.util.find_spec(f"app.modules.{_info.name}.models"):
        importlib.import_module(f"app.modules.{_info.name}.models")

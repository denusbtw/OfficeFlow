"""The booking selector can suggest a row, not a tool or mutation."""

import pytest
from pydantic import ValidationError

from app.agents import telegram_booking_cancel as model
from app.agents.telegram_rsvp_decisions import BookingCancelContract


def test_selection_admits_only_an_index():
    assert model.Selection(booking_index=None).booking_index is None
    with pytest.raises(ValidationError):
        model.Selection.model_validate({"booking_index": 1, "method": "POST"})
    with pytest.raises(ValidationError):
        model.Selection(booking_index=9)


def test_rsvp_action_is_not_a_booking_contract():
    with pytest.raises(ValidationError):
        BookingCancelContract.model_validate(
            {"kind": "telegram_private_rsvp_v1", "choice": "ACCEPTED"}
        )

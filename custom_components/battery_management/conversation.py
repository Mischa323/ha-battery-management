"""Chat with the assistant, through Home Assistant's Assist (11 December).

"kan je ook maken dat we kunnen chatten met de ai zodat we kunnen navragen wat
de reden is enzo en misschien aanpassingen als we dat willen". A conversation
agent: pick "Battery Management AI" in Assist - in the app, by voice, or on the
AI card - and ask why it charges tonight, when it will discharge, what it
advised this afternoon. Ask it to change something and it does, for at most a
day and within the bounds; "zet terug" takes it back.

The answers come from the provider set under Configure → AI assistant; what
the model reads and what it may change lives in `Assistant.async_chat`.
"""
from __future__ import annotations

from homeassistant.components import conversation
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import MATCH_ALL
from homeassistant.core import HomeAssistant
from homeassistant.helpers import intent
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import ulid as ulid_util

from .const import DOMAIN


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    async_add_entities([BatteryChatAgent(hass.data[DOMAIN][entry.entry_id], entry)])


class BatteryChatAgent(conversation.ConversationEntity):
    """Battery Management's assistant, as an Assist agent."""

    _attr_has_entity_name = True
    _attr_translation_key = "chat"
    _attr_icon = "mdi:robot-outline"

    def __init__(self, coordinator, entry: ConfigEntry) -> None:
        self.coordinator = coordinator
        self._attr_unique_id = f"{entry.entry_id}_chat"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name="Battery Management",
            manufacturer="Battery Management",
        )

    @property
    def supported_languages(self):
        # the model answers in Dutch whatever is asked; Assist may send any
        return MATCH_ALL

    async def async_process(
        self, user_input: conversation.ConversationInput
    ) -> conversation.ConversationResult:
        """One question in, one answer out - with the conversation remembered."""
        conversation_id = user_input.conversation_id or ulid_util.ulid_now()
        assistant = self.coordinator.assistant
        if assistant is None:
            text = "De AI-assistent is niet gestart."
        else:
            text = await assistant.async_chat(user_input.text, conversation_id)
        response = intent.IntentResponse(language=user_input.language)
        response.async_set_speech(text)
        return conversation.ConversationResult(
            response=response, conversation_id=conversation_id
        )

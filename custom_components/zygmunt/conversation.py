"""Standard Home Assistant conversation platform."""

import asyncio
import logging

from homeassistant.components import conversation
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .agent import Agent
from .const import CONTROL, NAME, WEATHER_CITY
from .gateway import AuthenticationError, GatewayError

PARALLEL_UPDATES = 0
_LOG = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant, entry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([ZygmuntConversation(entry)])


class ZygmuntConversation(conversation.ConversationEntity):
    """Expose the agent to both Assist voice and Assist chat."""

    _attr_name = NAME
    _attr_icon = "mdi:account-voice"
    _attr_should_poll = False

    def __init__(self, entry):
        self._entry = entry
        self._attr_unique_id = entry.entry_id
        control = entry.data.get(CONTROL) is True
        self._agent = Agent(
            entry.runtime_data, control=control, city=entry.data.get(WEATHER_CITY, "")
        )
        if control:
            self._attr_supported_features = (
                conversation.ConversationEntityFeature.CONTROL
            )

    @property
    def supported_languages(self) -> list[str]:
        return ["pl", "pl-PL"]

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        conversation.async_set_agent(self.hass, self._entry, self)

    async def async_will_remove_from_hass(self) -> None:
        self._agent.close()
        conversation.async_unset_agent(self.hass, self._entry)
        await super().async_will_remove_from_hass()

    async def _async_handle_message(
        self, user_input: conversation.ConversationInput, chat_log: conversation.ChatLog
    ) -> conversation.ConversationResult:
        try:
            async with asyncio.timeout(18):
                text = await self._agent.turn(
                    self.hass, user_input, chat_log.conversation_id
                )
        except AuthenticationError:
            text = "Sprawdź połączenie z bramką w ustawieniach Zygmunta."
        except GatewayError:
            text = "Nie udało mi się uzyskać odpowiedzi z bramki."
        except TimeoutError:
            text = "Minął czas oczekiwania. Sprawdź stan przed ponowieniem polecenia."
        except Exception as exc:  # noqa: BLE001 - prevent private details in HA traces
            # Never include the request, HTTP headers or device names in the log.
            _LOG.warning("Conversation failed (%s)", type(exc).__name__)
            text = "Nie mam pewnego wyniku. Nie ponawiam polecenia."
        chat_log.async_add_assistant_content_without_tools(
            conversation.AssistantContent(agent_id=self.entity_id, content=text)
        )
        return conversation.async_get_result_from_chat_log(user_input, chat_log)

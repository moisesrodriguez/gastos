"""Send one signed notice. Never raises: every problem becomes a failed result."""

import asyncio
import json
import logging
import ssl
import time
from dataclasses import dataclass

import httpx

from expense_intake.errors import InvalidInputError
from expense_intake.webhooks.security import SIGNATURE_HEADER, sign
from expense_intake.webhooks.targets import resolve_target

logger = logging.getLogger(__name__)

TOTAL_TIMEOUT_SECONDS = 10.0


@dataclass(frozen=True)
class DeliveryResult:
    status_code: int | None = None
    error: str | None = None

    @property
    def delivered(self) -> bool:
        return self.error is None


class WebhookSender:
    def __init__(
        self,
        *,
        allow_insecure: bool,
        timeout: float = TOTAL_TIMEOUT_SECONDS,
        ssl_context: ssl.SSLContext | None = None,
    ) -> None:
        self._allow_insecure = allow_insecure
        self._timeout = timeout
        self._client = httpx.AsyncClient(
            verify=ssl_context or ssl.create_default_context(),
            timeout=timeout,
            follow_redirects=False,
            trust_env=False,
            # Connections are opened by address. Reusing one could send a notice through
            # a TLS session that was verified for another host.
            limits=httpx.Limits(max_keepalive_connections=0),
        )

    async def send(self, url: str, secret: str, payload: dict) -> DeliveryResult:
        try:
            # Limits the whole delivery; the client's own timeout applies to each read.
            async with asyncio.timeout(self._timeout):
                status_code = await self._post(url, secret, payload)
        except (TimeoutError, httpx.TimeoutException):
            return DeliveryResult(error="timeout")
        except InvalidInputError as error:
            return DeliveryResult(error=error.code)
        except httpx.HTTPError:
            return DeliveryResult(error="connection_failed")
        except Exception:
            logger.exception("unexpected error while sending a webhook")
            return DeliveryResult(error="internal_error")
        if not httpx.codes.is_success(status_code):
            return DeliveryResult(status_code, error="unexpected_status")
        return DeliveryResult(status_code)

    async def _post(self, url: str, secret: str, payload: dict) -> int:
        target = await asyncio.to_thread(resolve_target, url, allow_insecure=self._allow_insecure)
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
        request = self._client.build_request(
            "POST",
            target.url.copy_with(host=target.address),
            content=body,
            headers={
                "Host": target.url.netloc.decode("ascii"),
                "Content-Type": "application/json",
                SIGNATURE_HEADER: sign(secret, int(time.time()), body),
            },
            extensions={"sni_hostname": target.hostname},
        )
        # Streaming avoids downloading the body: only the status matters.
        response = await self._client.send(request, stream=True)
        await response.aclose()
        return response.status_code

    async def close(self) -> None:
        await self._client.aclose()

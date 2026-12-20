"""Text-to-speech factory.

Primary: a cloud voice clone of HAL (Cartesia Sonic or ElevenLabs Flash).
Fallback: the local Piper HAL-9000 model served by ``piper.http_server``.
"""

from __future__ import annotations

import aiohttp
from loguru import logger
from pipecat.services.tts_service import TTSService

from hal.config import HALConfig, TTSProvider


def build_tts(config: HALConfig, *, session: aiohttp.ClientSession, provider: TTSProvider | None = None) -> TTSService:
    provider = provider or config.tts.provider
    tts_cfg = config.tts
    logger.info(f"TTS provider: {provider}")

    if provider == "cartesia":
        from pipecat.services.cartesia.tts import CartesiaTTSService, GenerationConfig

        settings = CartesiaTTSService.Settings(model=tts_cfg.cartesia_model, voice=tts_cfg.cartesia_voice_id)
        if tts_cfg.cartesia_speed is not None:
            settings.generation_config = GenerationConfig(speed=tts_cfg.cartesia_speed)
        return CartesiaTTSService(api_key=tts_cfg.cartesia_api_key, settings=settings)

    if provider == "elevenlabs":
        from pipecat.services.elevenlabs.tts import ElevenLabsTTSService

        return ElevenLabsTTSService(
            api_key=tts_cfg.elevenlabs_api_key,
            settings=ElevenLabsTTSService.Settings(model=tts_cfg.elevenlabs_model, voice=tts_cfg.elevenlabs_voice_id),
        )

    if provider == "piper":
        # pipecat's PiperHttpTTSService POSTs to base_url verbatim; the OHF-Voice /
        # rhasspy piper.http_server synthesises on POST "/", not "/synthesize". Pass the
        # server root so the request lands on the real endpoint.
        from pipecat.services.piper.tts import PiperHttpTTSService

        return PiperHttpTTSService(
            base_url=tts_cfg.piper_url,
            aiohttp_session=session,
            sample_rate=tts_cfg.piper_sample_rate,
        )

    raise ValueError(f"Unknown TTS provider: {provider}")

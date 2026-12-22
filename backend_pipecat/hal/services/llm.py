"""LLM factory: Claude for the conversation."""

from __future__ import annotations

from loguru import logger
from pipecat.services.anthropic.llm import AnthropicLLMService

from hal.config import HALConfig


def build_claude(config: HALConfig) -> AnthropicLLMService:
    llm_cfg = config.llm
    logger.info(f"LLM: {llm_cfg.model} (effort={llm_cfg.effort}, caching={llm_cfg.enable_prompt_caching})")
    return AnthropicLLMService(
        api_key=llm_cfg.api_key,
        settings=AnthropicLLMService.Settings(
            model=llm_cfg.model,
            max_tokens=llm_cfg.max_tokens,
            effort=llm_cfg.effort,
            enable_prompt_caching=llm_cfg.enable_prompt_caching,
            system_prompt_cache_ttl=llm_cfg.system_prompt_cache_ttl,
        ),
    )

"""
Agent — Translator Recipe

High-level API for managing Agora Conversational AI Agents for real-time
speech translation. The pipeline is:

  DeepgramSTT(language=SOURCE_LANG) → OpenAI (translate to TARGET_LANG) → MiniMaxTTS(TTS_VOICE)

On the V3 Platform API the source language is the ASR stage's `language`
(`pipeline.asr.language`), and the translation prompt is the agent's
`instructions`. OpenAI is Agora-managed (keyless by default). OPENAI_API_KEY is
optional — set it only if your account requires a BYO key.
"""
import logging
import os
from typing import Any, Dict

from agora_agent import AsyncAgora
from agora_agent.agentkit import Agent as AgoraAgent
from agora_agent.agentkit.vendors import DeepgramSTT, MiniMaxTTS, OpenAI
from translation_config import build_translation_instructions

logger = logging.getLogger("uvicorn.error")

DEFAULT_GREETING = "Hi! Speak to me and I'll translate."
OPENAI_CHAT_COMPLETIONS_URL = "https://api.openai.com/v1/chat/completions"

# Limits of the v3 API for RTC sessions.
MAX_CHANNEL_NAME_BYTES = 64
MAX_RTC_UID = 2147483647

TURN_DETECTION = {
    "speech_threshold": 0.5,
    "start_of_speech": {
        "type": "vad",
        "interrupt_duration_ms": 160,
        "prefix_padding_ms": 300,
    },
    "end_of_speech": {"type": "vad", "silence_duration_ms": 480},
}


def validate_session_args(channel_name: str, agent_uid: int, user_uid: int) -> None:
    """Reject values the v3 API would refuse before calling it."""
    if not channel_name or not str(channel_name).strip():
        raise ValueError("channel_name is required and cannot be empty")
    if len(str(channel_name).encode("utf-8")) > MAX_CHANNEL_NAME_BYTES:
        raise ValueError(f"channel_name must be at most {MAX_CHANNEL_NAME_BYTES} bytes")
    if agent_uid <= 0:
        raise ValueError("agent_uid is required and cannot be empty")
    if user_uid <= 0:
        raise ValueError("user_uid is required and cannot be empty")
    if agent_uid > MAX_RTC_UID or user_uid > MAX_RTC_UID:
        raise ValueError(f"agent_uid and user_uid must be at most {MAX_RTC_UID}")


class Agent:
    """
    High-level wrapper for Agora Conversational AI Agent for speech translation.

    Uses the managed OpenAI vendor (Agora-managed, keyless) to translate speech
    from SOURCE_LANG into TARGET_LANG, then speaks the result via MiniMaxTTS.
    No custom LLM endpoint or public tunnel is required. The SDK signs the agent's RTC + RTM token and authenticates
    the REST calls from the App ID and App Certificate.
    """

    def __init__(self):
        self.app_id = os.getenv("AGORA_APP_ID")
        self.app_certificate = os.getenv("AGORA_APP_CERTIFICATE")
        self.greeting = os.getenv("AGENT_GREETING", DEFAULT_GREETING)

        # OpenAI is Agora-managed (keyless). OPENAI_API_KEY is optional.
        self.openai_api_key = os.getenv("OPENAI_API_KEY")
        self.openai_model = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
        self.source_lang = os.getenv("SOURCE_LANG", "es")
        self.target_lang = os.getenv("TARGET_LANG", "English")
        self.tts_voice = os.getenv("TTS_VOICE", "English_captivating_female1")

        if not self.app_id or not self.app_certificate:
            raise ValueError("AGORA_APP_ID and AGORA_APP_CERTIFICATE are required")

        self.client = AsyncAgora(
            app_id=self.app_id,
            app_certificate=self.app_certificate,
        )

        # Track active sessions by session ID
        self._sessions: Dict[str, Any] = {}

    def _llm(self) -> OpenAI:
        # Without a key the LLM uses Agora-managed credentials. A BYO key needs the endpoint.
        byok = (
            {"api_key": self.openai_api_key, "base_url": OPENAI_CHAT_COMPLETIONS_URL}
            if self.openai_api_key
            else {}
        )
        return OpenAI(
            model=self.openai_model,
            failure_message="Please wait a moment.",
            max_history=50,
            temperature=0.3,
            **byok,
        )

    def configuration(self) -> AgoraAgent:
        # V3: the source language is the ASR stage's language (pipeline.asr.language).
        stt = DeepgramSTT(model="nova-3", language=self.source_lang)
        tts = MiniMaxTTS(model="speech-2.6-turbo", voice_id=self.tts_voice)

        return (
            AgoraAgent(
                client=self.client,
                instructions=build_translation_instructions(self.target_lang),
                greeting=self.greeting,
                turn_detection=TURN_DETECTION,
            )
            .with_stt(stt)
            .with_llm(self._llm())
            .with_tts(tts)
        )

    async def start(
        self,
        channel_name: str,
        agent_uid: int,
        user_uid: int,
    ) -> Dict[str, Any]:
        """Start translation agent."""
        validate_session_args(channel_name, agent_uid, user_uid)

        session = self.configuration().create_async_session(
            channel=channel_name,
            agent_uid=str(agent_uid),
            remote_uids=[str(user_uid)],
            idle_timeout=30,
            max_duration=3600,  # hard stop after one hour (seconds)
            audio_scenario="chorus",  # web client → ultra-low-latency chorus profile
        )

        logger.info(
            "Starting translation agent channel=%s agent_uid=%s user_uid=%s "
            "source_lang=%s target_lang=%s",
            channel_name,
            agent_uid,
            user_uid,
            self.source_lang,
            self.target_lang,
        )

        try:
            # start() returns the session ID, which /stopAgent needs.
            agent_id = await session.start()
        except Exception:
            logger.exception(
                "Failed to start translation agent channel=%s agent_uid=%s user_uid=%s",
                channel_name,
                agent_uid,
                user_uid,
            )
            raise

        # Save session for later stop
        self._sessions[agent_id] = session

        logger.info(
            "Started translation agent agent_id=%s channel=%s",
            agent_id,
            channel_name,
        )

        return {
            "agent_id": agent_id,
            "channel_name": channel_name,
            "status": "started",
        }

    async def stop(self, agent_id: str) -> None:
        """Stop a session. Succeeds if it has already ended or is already stopping."""
        if not agent_id or not str(agent_id).strip():
            raise ValueError("agent_id is required and cannot be empty")

        session = self._sessions.pop(agent_id, None)
        try:
            if session:
                await session.stop()
            else:
                # Not started by this process, for example after a restart.
                await self.client.stop_agent(agent_id)
        except Exception:
            # The agent may still be running. Keep the session so the caller can retry.
            if session:
                self._sessions[agent_id] = session
            logger.exception("Failed to stop agent agent_id=%s", agent_id)
            raise

        logger.info("Stopped agent agent_id=%s", agent_id)

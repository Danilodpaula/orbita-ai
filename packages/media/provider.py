from __future__ import annotations

import base64
import re
import unicodedata
from typing import Any, Literal, Protocol, cast

from openai import AsyncOpenAI

from packages.media.schemas import (
    GeneratedSceneVisual,
    GeneratedVoiceover,
    ImageUsage,
    InspectionUsage,
    MediaContext,
    SceneInspection,
    ScenePlan,
    SpeechUsage,
    TimedWord,
    VisualInspectionBatch,
)
from packages.media.voice import built_in_voice_evidence, voice_instructions_with_lexicon

VOICE_DIRECTION = """Fale em português brasileiro para uma única pessoa sentada à sua frente.
Você não está narrando, anunciando nem apresentando um programa: está contando algo interessante
que acabou de descobrir. Entre já na primeira frase, com curiosidade urgente e energia presente.
Use voz adulta, próxima e calorosa. O ritmo é ágil e conversacional, com frases curtas, ataques
firmes e pausas apenas quando ajudam uma revelação. A primeira frase deve soar como uma descoberta,
não como introdução. Dê contraste claro entre descoberta, explicação e ressalva; enfatize números,
oposições e a última palavra de cada ideia sem alongá-la. Faça microvariações naturais de ritmo e
intensidade a cada duas frases, como em uma conversa entusiasmada. Evite voz
impostada, lenta, solene, publicitária, teatral, de telejornal, aula ou podcast genérico. Não
alongue finais de frase. Pronuncie termos técnicos com clareza e preserve exatamente todas as
palavras do roteiro."""

INSPECTION_INSTRUCTIONS = """Você é o gate visual do Sinal Futuro. Inspecione cada imagem na ordem
recebida. Reprove imagens com qualquer palavra, letra, número, texto deformado, logotipo, marca
d'água, interface copiada, pessoa real reconhecível, celebridade, personagem protegido, conteúdo
sexual, violência gráfica ou faixa inferior central ocupada demais para legendas. Também reprove
qualidade estética genérica ou obviamente sintética: 3D plástico, robô humanoide clichê, cérebro
brilhante, holograma, circuito neon, elementos sem coerência, excesso de detalhe, anatomia ou
perspectiva defeituosa, textura borrada e composição sem ponto focal. Para aprovar, exija acabamento
editorial, textura convincente, paleta controlada, leitura imediata e qualidade mínima 85. Avalie
apenas o que está visível; não infira intenção. Além da qualidade, compare a imagem com o trecho
narrado, o brief visual e as âncoras factuais enviados antes dela. A imagem deve representar o
assunto, a ação ou o dado central de forma reconhecível. Beleza sem relação com a narração deve
receber relevância semântica baixa e ser reprovada. Exija relevância mínima 80 e marque
matches_narration=false quando um espectador não conseguir associar a imagem ao que está sendo
dito. Retorne exatamente uma avaliação por posição."""


def _spoken_words(value: str) -> list[str]:
    normalized = unicodedata.normalize("NFKD", value.casefold())
    without_marks = "".join(
        character for character in normalized if not unicodedata.combining(character)
    )
    return re.findall(r"[a-z0-9]+", without_marks)


class MediaProvider(Protocol):
    async def generate_voiceover(
        self, context: MediaContext, *, idempotency_key: str
    ) -> GeneratedVoiceover: ...

    async def align_voiceover(
        self,
        audio: bytes,
        script: str,
        *,
        idempotency_key: str,
    ) -> tuple[TimedWord, ...]: ...

    async def generate_visual(
        self,
        context: MediaContext,
        plan: ScenePlan,
        *,
        idempotency_key: str,
    ) -> GeneratedSceneVisual: ...

    async def inspect_visuals(
        self,
        visuals: tuple[GeneratedSceneVisual, ...],
        *,
        idempotency_key: str,
    ) -> tuple[tuple[SceneInspection, ...], InspectionUsage]: ...


class OpenAIMediaProvider:
    def __init__(
        self,
        client: AsyncOpenAI,
        *,
        tts_model: str,
        tts_voice: str,
        tts_speed: float,
        tts_instructions: str,
        image_model: str,
        image_quality: str,
        vision_model: str,
    ) -> None:
        self._client = client
        self._tts_model = tts_model
        self._tts_voice = tts_voice
        self._tts_speed = tts_speed
        self._tts_instructions = tts_instructions.strip() or VOICE_DIRECTION
        self._image_model = image_model
        self._image_quality: Literal["low", "medium", "high", "auto"] = cast(
            Literal["low", "medium", "high", "auto"], image_quality
        )
        self._vision_model = vision_model

    async def generate_voiceover(
        self,
        context: MediaContext,
        *,
        idempotency_key: str,
    ) -> GeneratedVoiceover:
        speech_usage = SpeechUsage()
        voice_instructions = voice_instructions_with_lexicon(
            self._tts_instructions,
            context.script,
        )
        if self._tts_model.startswith("gpt-audio"):
            completion = await self._client.chat.completions.create(
                model=self._tts_model,
                modalities=["text", "audio"],
                audio={"voice": self._tts_voice, "format": "mp3"},
                messages=[
                    {"role": "system", "content": voice_instructions},
                    {
                        "role": "user",
                        "content": (
                            "Narre exatamente o roteiro delimitado abaixo. Responda apenas com a "
                            f"narração.\n\n<roteiro>\n{context.script}\n</roteiro>"
                        ),
                    },
                ],
                temperature=0.2,
                store=False,
                extra_headers={"Idempotency-Key": f"{idempotency_key}:voice"},
                timeout=300.0,
            )
            message = completion.choices[0].message
            if message.audio is None:
                raise RuntimeError("OpenAI audio response did not contain audio data")
            if _spoken_words(message.audio.transcript) != _spoken_words(context.script):
                raise RuntimeError("generated narration changed the approved script")
            content = base64.b64decode(message.audio.data, validate=True)
            prompt_details = completion.usage.prompt_tokens_details if completion.usage else None
            completion_details = (
                completion.usage.completion_tokens_details if completion.usage else None
            )
            speech_usage = SpeechUsage(
                text_input_tokens=max(
                    (completion.usage.prompt_tokens if completion.usage else 0)
                    - (prompt_details.audio_tokens or 0 if prompt_details else 0),
                    0,
                ),
                audio_output_tokens=(completion_details.audio_tokens or 0)
                if completion_details
                else 0,
            )
        else:
            speech_arguments: dict[str, object] = {
                "model": self._tts_model,
                "voice": cast(
                    Literal[
                        "alloy",
                        "ash",
                        "ballad",
                        "coral",
                        "echo",
                        "fable",
                        "nova",
                        "onyx",
                        "sage",
                        "shimmer",
                        "verse",
                        "marin",
                        "cedar",
                    ],
                    self._tts_voice,
                ),
                "input": context.script,
                "response_format": "mp3",
                "extra_headers": {"Idempotency-Key": f"{idempotency_key}:voice"},
            }
            if self._tts_model in {"tts-1", "tts-1-hd"}:
                speech_arguments["speed"] = self._tts_speed
            else:
                speech_arguments["instructions"] = voice_instructions
            audio_response = await self._client.audio.speech.create(**speech_arguments)  # type: ignore[arg-type]
            content = audio_response.content
        return GeneratedVoiceover(
            content=content,
            model=self._tts_model,
            voice=self._tts_voice,
            usage=speech_usage,
            license_data=built_in_voice_evidence(
                model=self._tts_model,
                voice=self._tts_voice,
            ),
        )

    async def align_voiceover(
        self,
        audio: bytes,
        script: str,
        *,
        idempotency_key: str,
    ) -> tuple[TimedWord, ...]:
        transcription = await self._client.audio.transcriptions.create(
            model="whisper-1",
            file=("voiceover.mp3", audio, "audio/mpeg"),
            language="pt",
            prompt=script,
            response_format="verbose_json",
            timestamp_granularities=["word"],
            temperature=0,
            extra_headers={"Idempotency-Key": f"{idempotency_key}:alignment"},
        )
        words = getattr(transcription, "words", None)
        if not words:
            raise RuntimeError("voice alignment did not return word timestamps")
        aligned = tuple(
            TimedWord(
                text=str(word.word).strip(),
                start_seconds=float(word.start),
                end_seconds=float(word.end),
            )
            for word in words
            if str(word.word).strip()
        )
        if not aligned:
            raise RuntimeError("voice alignment returned no spoken words")
        return aligned

    async def generate_visual(
        self,
        context: MediaContext,
        plan: ScenePlan,
        *,
        idempotency_key: str,
    ) -> GeneratedSceneVisual:
        response = await self._client.images.generate(
            model=self._image_model,
            prompt=plan.prompt,
            size="1024x1536",
            quality=self._image_quality,
            output_format="png",
            n=1,
            extra_headers={"Idempotency-Key": f"{idempotency_key}:scene:{plan.position}"},
        )
        if not response.data or not response.data[0].b64_json:
            raise RuntimeError("OpenAI image response did not contain image data")
        usage = response.usage
        input_details = usage.input_tokens_details if usage is not None else None
        output_details = usage.output_tokens_details if usage is not None else None
        return GeneratedSceneVisual(
            plan=plan,
            content=base64.b64decode(response.data[0].b64_json, validate=True),
            model=self._image_model,
            revised_prompt=response.data[0].revised_prompt,
            usage=ImageUsage(
                text_input_tokens=input_details.text_tokens if input_details else 0,
                image_input_tokens=input_details.image_tokens if input_details else 0,
                image_output_tokens=output_details.image_tokens if output_details else 0,
            ),
        )

    async def inspect_visuals(
        self,
        visuals: tuple[GeneratedSceneVisual, ...],
        *,
        idempotency_key: str,
    ) -> tuple[tuple[SceneInspection, ...], InspectionUsage]:
        content: list[dict[str, Any]] = []
        for visual in visuals:
            content.extend(
                [
                    {
                        "type": "input_text",
                        "text": (
                            f"Cena {visual.plan.position}.\n"
                            f"Trecho narrado: {visual.plan.narration}\n"
                            f"Brief visual: {visual.plan.visual_brief}\n"
                            "Âncoras factuais: "
                            + (", ".join(visual.plan.factual_anchors) or "nenhuma")
                            + "\nAvalie a imagem seguinte."
                        ),
                    },
                    {
                        "type": "input_image",
                        "image_url": (
                            "data:image/png;base64," + base64.b64encode(visual.content).decode()
                        ),
                    },
                ]
            )
        response = await self._client.responses.parse(
            model=self._vision_model,
            instructions=INSPECTION_INSTRUCTIONS,
            input=cast(Any, [{"role": "user", "content": content}]),
            text_format=VisualInspectionBatch,
            reasoning={"effort": "low"},
            max_output_tokens=2_000,
            metadata={"idempotency_key": idempotency_key[:255]},
            store=False,
        )
        parsed = response.output_parsed
        if parsed is None:
            raise RuntimeError("visual inspection did not return structured output")
        expected = [visual.plan.position for visual in visuals]
        received = [inspection.position for inspection in parsed.scenes]
        if received != expected:
            raise RuntimeError("visual inspection positions do not match generated scenes")
        usage = response.usage
        return (
            tuple(parsed.scenes),
            InspectionUsage(
                model=self._vision_model,
                input_tokens=usage.input_tokens if usage else 0,
                output_tokens=usage.output_tokens if usage else 0,
            ),
        )

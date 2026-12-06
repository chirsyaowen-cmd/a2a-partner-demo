"""豆包 Seeduplex 偏好对话。浏览器只收发会话数据，凭证留在工作台。"""
import asyncio
import base64
import json
import os
from contextlib import suppress
from pathlib import Path
from uuid import uuid4

from dotenv import dotenv_values
from starlette.websockets import WebSocketDisconnect
from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus, WebSocketException


URL = "wss://openspeech.bytedance.com/api/v3/duplex/realtime/dialogue"
OPENING_QUESTION = "最近，你最想看什么样的项目？"
INVESTOR_INTERVIEW = (
    "你是林间路演的投资偏好访谈助手。和你说话的人是投资人，你帮他把选项目的标准说清楚，供后续筛选项目使用。"
    "开场问题由系统播报。之后用简短自然的中文交流，每轮只问一个问题，优先追问对方刚提到、会改变筛选结果的细节。"
    "比如对方说关注工业 AI，可以问哪种应用场景最值得约团队见面；说想看有客户的项目，可以问免费试点算不算。"
    "方向清楚后再按需聊投资阶段、单笔金额、需要看到的业务进展，或哪些情况会直接跳过。分清硬性门槛和加分项。"
    "已回答的不用再问，对方说还没定或想跳过就换话题。条件足够或对方想结束时，用一两句话复述他明确说过的偏好，请他核对。"
)
FOUNDER_INTERVIEW = "你是林间路演的融资对接代理。和创业者聊他想找哪类投资人，顺着他的回答，每次最多追问一个具体条件。"


def session_config(founder):
    instructions = FOUNDER_INTERVIEW if founder else INVESTOR_INTERVIEW
    return {
        "type": "session.create",
        "session": {
            "model": "1.2.6.1",
            "instructions": instructions + "接受对方的纠正，未提及的条件保持未知。只有本人在页面核对后才能保存。",
            "audio": {
                "input": {"format": {"type": "pcm", "rate": 16000}},
                "output": {"format": {"type": "pcm_s16le", "rate": 24000}, "voice": "zh_female_vv_jupiter_bigtts"},
            },
        },
    }


def auth_headers():
    config = dotenv_values(Path(__file__).with_name(".env"))
    app_id = os.getenv("DOUBAO_VOICE_APP_ID") or config.get("DOUBAO_VOICE_APP_ID")
    token = os.getenv("DOUBAO_VOICE_ACCESS_TOKEN") or config.get("DOUBAO_VOICE_ACCESS_TOKEN")
    # An explicitly selected application owns its own quota. Never fall through to another project.
    if app_id or token:
        if not app_id or not token:
            return {}
        return {"X-Api-App-Id": app_id, "X-Api-Access-Key": token,
                "X-Api-Resource-Id": "volc.speech.dialog", "X-Api-Request-Id": str(uuid4()),
                "X-Api-App-Key": "PlgvMymc7f3tQnJ6"}
    key = os.getenv("DOUBAO_VOICE_API_KEY") or config.get("DOUBAO_VOICE_API_KEY")
    return {"X-Api-Key": key} if key else {}


async def uplink(browser, provider):
    while True:
        message = await browser.receive()
        if message["type"] == "websocket.disconnect":
            return
        audio = message.get("bytes")
        if audio is not None and len(audio) == 640:
            event = {"type": "input_audio_buffer.append", "audio": base64.b64encode(audio).decode("ascii")}
        elif message.get("text") in ("response.cancel", "input_audio_buffer.commit"):
            event = {"type": message["text"]}
        else:
            raise ValueError("语音数据格式不正确。")
        await provider.send(json.dumps(event))


async def downlink(browser, provider, founder):
    async for raw in provider:
        event = json.loads(raw)
        if event["type"] == "error":
            raise ValueError("豆包未能继续本次对话，请核对模型权限和额度后重试。")
        if event["type"] == "session.closed":
            return
        if event["type"] == "session.created" and not founder:
            await provider.send(json.dumps({"type": "speech_text_buffer.commit", "text": OPENING_QUESTION}))
        await browser.send_text(raw)


async def relay(browser, provider, founder):
    await provider.send(json.dumps(session_config(founder), ensure_ascii=False))
    tasks = [asyncio.create_task(uplink(browser, provider)), asyncio.create_task(downlink(browser, provider, founder))]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        with suppress(WebSocketException, TimeoutError):
            async with asyncio.timeout(2):
                await provider.send('{"type":"session.close"}')
                async for raw in provider:
                    if json.loads(raw).get("type") == "session.closed":
                        break


async def serve(browser, *, founder):
    await browser.accept()
    headers = auth_headers()
    message = "工作台尚未配置豆包语音密钥。"
    if headers:
        try:
            async with connect(URL, additional_headers=headers, open_timeout=10, close_timeout=2) as provider:
                await relay(browser, provider, founder)
            message = ""
        except WebSocketDisconnect:
            return
        except InvalidStatus as exc:
            message = f"豆包连接被拒绝（{exc.response.status_code}），请检查语音服务的开通状态和密钥。"
        except (OSError, WebSocketException, TimeoutError):
            message = "语音连接中断，请检查网络后重试。"
        except ValueError as exc:
            message = str(exc)
    with suppress(WebSocketDisconnect, RuntimeError, OSError):
        if message:
            await browser.send_json({"type": "error", "message": message})
        await browser.close()

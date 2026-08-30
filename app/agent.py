import os
from google import genai

client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))

class Agent:
    def __init__(self):
        self.client = client

    def run(self, history: list[dict]):
        user_text = ""
        for msg in reversed(history):
            if msg.get("role") == "user":
                user_text = msg.get("content", "")
                break
        
        response = self.client.models.generate_content(
            model="gemini-2.5-flash",
            contents=user_text or "Hello",
        )
        return response.text, history

async def run_agent(user_query: str) -> str:
    response = await client.aio.models.generate_content(
        model="gemini-2.5-flash",
        contents=user_query,
    )
    return response.text

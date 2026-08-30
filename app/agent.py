import os
from google import genai

client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))

async def run_agent(user_query: str) -> str:
    response = await client.aio.models.generate_content(
        model="gemini-2.5-flash",
        contents=user_query,
    )
    return response.text

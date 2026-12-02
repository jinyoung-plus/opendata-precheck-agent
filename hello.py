from dotenv import load_dotenv
from langchain_anthropic import ChatAnthropic

load_dotenv()  # .env의 ANTHROPIC_API_KEY를 환경변수로 올림

MODEL = "claude-haiku-5-5"

model = ChatAnthropic(model=MODEL, max_tokens=200)
response = model.invoke("공공데이터 개방이 왜 중요한지 한 문장으로 말해 줘.")

print(response.content)
print(response.usage_metadata)
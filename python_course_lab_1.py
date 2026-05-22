from pydantic import BaseModel
from fastapi import FastAPI

app = FastAPI()


class ChunkResponse(BaseModel):
    chunks: list[str]
    count: int


@app.get('/chunks' , response_model=ChunkResponse)
async def get_chunk(text: str, size: int = 512) -> ChunkResponse:
    words = text.split(" ")
    chunks = [" ".join(words[i : i + size]) for i in range(0, len(words), size)]
    return ChunkResponse(chunks=chunks, count=len(chunks))

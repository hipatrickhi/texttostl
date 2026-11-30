// 줄 단위 JSON(NDJSON) 응답 읽기. 서버의 생성·대화 스트림이 {"type": ...} 한 줄씩 보낸다.

export type StreamEvent = { type: string; [key: string]: unknown };

/** 응답 본문을 줄마다 JSON 으로 읽어 onEvent 에 넘긴다. onEvent 가 예외를 던지면 읽기를 멈추고 그대로 던진다. */
export async function readNdjson(response: Response, onEvent: (event: StreamEvent) => void): Promise<void> {
  if (!response.body) throw new Error('응답이 비어 있어요.');
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let pending = '';
  const consume = (line: string) => {
    if (!line.trim()) return;
    onEvent(JSON.parse(line) as StreamEvent);
  };
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    pending += decoder.decode(value, { stream: true });
    const lines = pending.split('\n');
    pending = lines.pop() ?? '';
    lines.forEach(consume);
  }
  if (pending.trim()) consume(pending);
}

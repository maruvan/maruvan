export interface ServerEvent {
  name: string;
  data: Record<string, unknown>;
}

/** Server-Sent Events out of the pieces of a stream. EventSource cannot send the token. */
export class EventParser {
  #rest = "";

  push(piece: string): ServerEvent[] {
    const blocks = (this.#rest + piece).split("\n\n");
    this.#rest = blocks.pop() ?? "";
    const events: ServerEvent[] = [];
    for (const block of blocks) {
      let name = "message";
      let data = "";
      for (const line of block.split("\n")) {
        if (line.startsWith("event: ")) name = line.slice(7);
        else if (line.startsWith("data: ")) data += line.slice(6);
      }
      if (data) events.push({ name, data: JSON.parse(data) });
    }
    return events;
  }
}

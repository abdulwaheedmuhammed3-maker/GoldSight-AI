import { afterEach, describe, expect, it, vi } from "vitest";
import { SiftingIoAdapter } from "./siftingio-adapter";

class MockWebSocket {
  static readonly CONNECTING = 0;
  static readonly OPEN = 1;
  static readonly CLOSING = 2;
  static readonly CLOSED = 3;

  static latest: MockWebSocket | null = null;

  readonly url: string;
  readonly sent: string[] = [];
  readyState = MockWebSocket.CONNECTING;
  onopen: (() => void) | null = null;
  onmessage: ((event: MessageEvent<string>) => void) | null = null;
  onerror: (() => void) | null = null;
  onclose: ((event: CloseEvent) => void) | null = null;
  closed = false;

  constructor(url: string) {
    this.url = url;
    MockWebSocket.latest = this;
  }

  send(payload: string): void {
    this.sent.push(payload);
  }

  open(): void {
    this.readyState = MockWebSocket.OPEN;
    this.onopen?.();
  }

  message(payload: unknown): void {
    this.onmessage?.({ data: JSON.stringify(payload) } as MessageEvent<string>);
  }

  close(code = 1000, reason = ""): void {
    this.closed = true;
    this.readyState = MockWebSocket.CLOSED;
    this.onclose?.({ code, reason } as CloseEvent);
  }
}

afterEach(() => {
  vi.unstubAllGlobals();
  MockWebSocket.latest = null;
});

describe("SiftingIO personal WebSocket connection allowance", () => {
  it("uses an authenticated one-connection personal key instead of closing its accepted socket", () => {
    vi.stubGlobal("WebSocket", MockWebSocket);

    const adapter = new SiftingIoAdapter("personal-siftingio-key", ["EURUSD"]);
    const statuses: string[] = [];
    const connection = adapter.connect("EURUSD", {
      onQuote: () => undefined,
      onStatus: (status) => statuses.push(status),
    });

    const socket = MockWebSocket.latest;
    expect(socket).not.toBeNull();
    expect(socket?.url).toContain("wss://stream.sifting.io/ws/v1");
    socket?.open();

    // SiftingIO sends active_conn=1 because this accepted socket now occupies
    // the account's single allowed connection. That is not a reason to close it.
    socket?.message({
      f: "ack",
      op: "auth",
      tier: "free",
      max_conn: 1,
      max_subs: 5,
      active_conn: 1,
    });

    expect(socket?.closed).toBe(false);
    expect(socket?.sent.map((raw) => JSON.parse(raw))).toContainEqual({
      op: "subscribe",
      product: "fx",
      symbols: ["EURUSD"],
    });

    socket?.message({ f: "ack", op: "subscribe", symbols: ["EURUSD"] });
    expect(statuses).toContain("CONNECTED");

    connection.close();
    expect(socket?.closed).toBe(true);
  });
});

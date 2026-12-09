import { afterEach, describe, expect, it, vi } from "vitest";
import { SiftingIoAdapter } from "./siftingio-adapter";

class MockRelayWebSocket {
  static readonly CONNECTING = 0;
  static readonly OPEN = 1;
  static readonly CLOSING = 2;
  static readonly CLOSED = 3;
  static latest: MockRelayWebSocket | null = null;

  readonly url: string;
  readonly protocols: string[];
  readonly sent: string[] = [];
  readyState = MockRelayWebSocket.CONNECTING;
  onopen: ((event: Event) => void) | null = null;
  onmessage: ((event: MessageEvent<string>) => void) | null = null;
  onerror: ((event: Event) => void) | null = null;
  onclose: ((event: CloseEvent) => void) | null = null;

  constructor(url: string, protocols?: string | string[]) {
    this.url = url;
    this.protocols = Array.isArray(protocols) ? protocols : protocols ? [protocols] : [];
    MockRelayWebSocket.latest = this;
  }

  send(payload: string): void {
    this.sent.push(payload);
  }

  open(): void {
    this.readyState = MockRelayWebSocket.OPEN;
    this.onopen?.(new Event("open"));
  }

  frame(payload: unknown): void {
    this.onmessage?.(new MessageEvent("message", { data: JSON.stringify(payload) }));
  }

  close(code = 1000, reason = ""): void {
    this.readyState = MockRelayWebSocket.CLOSED;
    this.onclose?.({ type: "close", code, reason, wasClean: true } as CloseEvent);
  }
}

afterEach(() => {
  MockRelayWebSocket.latest = null;
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("V2 shared SiftingIO backend relay", () => {
  it("uses a short-lived backend ticket and promotes only subsequent provider ticks to LIVE", async () => {
    const fetchCalls: Array<{ url: string; init?: RequestInit }> = [];
    vi.stubGlobal("WebSocket", MockRelayWebSocket as unknown as typeof WebSocket);
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      fetchCalls.push({ url, init });
      if (url.endsWith("/api/v1/direct-feed/siftingio/stream-session")) {
        return new Response(JSON.stringify({
          ticket: "relay-ticket-for-regression-test-123456789",
          expires_in_seconds: 60,
          symbols: ["EURUSD"],
          transport: "BACKEND_RELAY",
        }), { status: 200, headers: { "Content-Type": "application/json" } });
      }
      if (url.includes("/api/v1/direct-feed/siftingio/snapshot/forex")) {
        return new Response(JSON.stringify({ data: [], errors: {} }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(JSON.stringify({ detail: "Unexpected test request." }), {
        status: 404,
        headers: { "Content-Type": "application/json" },
      });
    }));

    const quotes: Array<{ transport: string; price: number }> = [];
    const statuses: string[] = [];
    const adapter = new SiftingIoAdapter("device-key-for-test", ["EURUSD"]);
    const connection = adapter.connect("EURUSD", {
      onQuote: (quote) => quotes.push({ transport: quote.transport ?? "unknown", price: quote.price }),
      onStatus: (status) => statuses.push(status),
    });

    await vi.waitFor(() => expect(MockRelayWebSocket.latest).not.toBeNull());
    const socket = MockRelayWebSocket.latest;
    expect(socket).not.toBeNull();
    expect(fetchCalls.some((call) => call.url.endsWith("/stream-session"))).toBe(true);
    const sessionRequest = fetchCalls.find((call) => call.url.endsWith("/stream-session"));
    expect((sessionRequest?.init?.headers as Record<string, string>)["X-API-Key"]).toBe("device-key-for-test");

    expect(socket?.url).toContain("/api/v1/direct-feed/siftingio/stream");
    expect(socket?.url).not.toContain("relay-ticket");
    expect(socket?.protocols).toContain("tradesight-relay");
    expect(socket?.protocols).toContain("tradesight-ticket.relay-ticket-for-regression-test-123456789");
    expect(socket?.url).not.toContain("stream.sifting.io");

    socket?.open();
    socket?.frame({ f: "ack", op: "auth", tier: "backend-relay", max_subs: 1, relay: true });
    expect(socket?.sent.map((raw) => JSON.parse(raw))).toContainEqual({
      op: "subscribe",
      product: "fx",
      symbols: ["EURUSD"],
    });

    socket?.frame({
      f: "status",
      status: "CONNECTED",
      symbols: ["EURUSD"],
      detail: "Backend SiftingIO subscription acknowledged.",
    });
    socket?.frame({
      f: "tick",
      s: "EURUSD",
      p: "1.08425",
      b: "1.08420",
      a: "1.08430",
      t: Date.now() - 500,
      initial: true,
    });
    expect(quotes.at(-1)?.transport).toBe("WEBSOCKET_SNAPSHOT");

    await new Promise((resolve) => setTimeout(resolve, 2));
    socket?.frame({
      f: "tick",
      s: "EURUSD",
      p: "1.08435",
      b: "1.08430",
      a: "1.08440",
      t: Date.now(),
      initial: false,
    });
    expect(quotes.at(-1)?.transport).toBe("WEBSOCKET");
    expect(statuses).toContain("CONNECTED");

    connection.close();
    expect(socket?.readyState).toBe(MockRelayWebSocket.CLOSED);
  });
});


describe("V2 SiftingIO rate-limit fallback", () => {
  it("does not fan out REST snapshots when a selected stream session is rate limited", async () => {
    const fetchCalls: string[] = [];
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      fetchCalls.push(url);
      if (url.endsWith("/api/v1/direct-feed/siftingio/stream-session")) {
        return new Response(JSON.stringify({ detail: "Too many requests." }), {
          status: 429,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(JSON.stringify({ data: [], errors: {} }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }));

    const statuses: string[] = [];
    const adapter = new SiftingIoAdapter("device-key-for-test", ["EURUSD"]);
    const connection = adapter.connect("EURUSD", {
      onQuote: () => undefined,
      onStatus: (status) => statuses.push(status),
    });

    await vi.waitFor(() => {
      expect(fetchCalls.some((url) => url.endsWith("/stream-session"))).toBe(true);
    });
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(statuses).toContain("CONNECTING");
    expect(statuses).not.toContain("ERROR");
    expect(fetchCalls.some((url) => url.includes("/snapshot/forex"))).toBe(false);
    expect(MockRelayWebSocket.latest).toBeNull();

    connection.close();
  });
});

import { describe, expect, it } from "vitest";
import {
  formatInstrumentPrice,
  getInstrumentPriceDigits,
} from "./instrument-price-format";

describe("V1-compatible instrument price precision", () => {
  it.each([
    ["BTCUSD", 2],
    ["XAUUSD", 2],
    ["USDNGN", 2],
    ["USDJPY", 3],
    ["EURUSD", 5],
    ["XAGUSD", 5],
  ])("uses %i decimal places for %s", (instrument, digits) => {
    expect(getInstrumentPriceDigits(instrument)).toBe(digits);
  });

  it("formats BTCUSD values without provider padding zeros", () => {
    expect(formatInstrumentPrice(67432.12000000, "BTCUSD")).toBe("67,432.12");
  });

  it("formats Gold and JPY to the V1 precision", () => {
    expect(formatInstrumentPrice(2365.1, "XAUUSD")).toBe("2,365.10");
    expect(formatInstrumentPrice(149.12345, "USDJPY")).toBe("149.123");
  });

  it("returns a dash for non-finite prices", () => {
    expect(formatInstrumentPrice(Number.NaN, "BTCUSD")).toBe("—");
  });
});

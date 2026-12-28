import { describe, expect, it } from "vitest";
import { getWaFormContext } from "../waForm";

describe("WhatsApp form links", () => {
  it("formats the linked phone and preserves the reference", () => {
    const result = getWaFormContext("?phone=%2B15551234567&src=wa&ref=a%2Bb", "/forms/renewal");
    expect(result.formattedPhone).toBe("(555) 123-4567");
    expect(result.payload).toEqual({ wa_phone: "5551234567", src: "wa", ref: "a+b" });
  });

  it("leaves ordinary and CRM forms unchanged", () => {
    expect(getWaFormContext("", "/forms/changes").formattedPhone).toBe("");
    expect(getWaFormContext("?phone=5551234567", "/crm/forms/changes").payload).toEqual({});
    expect(getWaFormContext("?phone=123", "/forms/urgent").formattedPhone).toBe("");
  });
});

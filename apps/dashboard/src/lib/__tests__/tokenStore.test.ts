import { afterEach, describe, expect, it } from "vitest";
import { loadChat, saveChat } from "@/lib/sandboxChatStore";
import {
  clearToken,
  getToken,
  setAccessToken,
  setToken,
} from "@/lib/tokenStore";

it("clears only Sandbox transcripts and credentials on sign-out or a forced logout", () => {
  const legacy = "inferia.sandbox.chat.v1::deployment";
  const message = { id: "1", role: "user" as const, content: "private", timestamp: new Date() };
  localStorage.setItem(legacy, JSON.stringify({ v: 1, messages: [message] }));
  localStorage.setItem("theme", "dark");
  expect(loadChat("deployment")).toEqual([]);
  saveChat("operator-a", [message]);
  saveChat("operator-b", [message]);
  expect(localStorage.length).toBe(2);
  expect(loadChat("operator-a")).toHaveLength(1);
  clearToken();
  expect(loadChat("operator-a")).toEqual([]);
  expect(loadChat("operator-b")).toEqual([]);
  expect(localStorage.getItem(legacy)).toBeNull();
  expect(localStorage.getItem("theme")).toBe("dark");
  localStorage.removeItem("theme");
});

describe("tokenStore.setAccessToken", () => {
  afterEach(() => clearToken());

  it("is an alias for setToken (writes the in-memory access token)", () => {
    setAccessToken("abc.def.ghi");
    expect(getToken()).toBe("abc.def.ghi");
  });

  it("accepts null to clear the in-memory access token", () => {
    setToken("seeded");
    setAccessToken(null);
    expect(getToken()).toBeNull();
  });

  it("does not touch sessionStorage when called with a JWT", () => {
    const before = sessionStorage.length;
    setAccessToken("abc.def.ghi");
    expect(sessionStorage.length).toBe(before);
  });
});

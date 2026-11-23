import { beforeEach, describe, expect, it, vi } from "vitest";

const { get } = vi.hoisted(() => ({ get: vi.fn() }));

vi.mock("axios", () => ({
  default: {
    create: () => ({
      get,
      post: vi.fn(),
      interceptors: { response: { use: vi.fn() } },
    }),
  },
}));

import { fetchAllPages, withQueryParams } from "@/lib/api";

describe("fetchAllPages", () => {
  beforeEach(() => {
    get.mockReset();
  });

  it("asks for a larger page and loads the rest together", async () => {
    let inFlight = 0;
    let maxInFlight = 0;

    get.mockImplementation(async (url: string) => {
      const page = Number(new URL(url, "http://local").searchParams.get("page"));
      inFlight += 1;
      maxInFlight = Math.max(maxInFlight, inFlight);
      await new Promise((resolve) => setTimeout(resolve, 20));
      inFlight -= 1;

      if (page === 1) {
        return {
          data: {
            count: 30,
            next: "http://local/api/tickets/?page=2",
            results: [1, 2, 3, 4, 5, 6, 7, 8, 9, 10],
          },
        };
      }
      const start = (page - 1) * 10 + 1;
      return { data: { count: 30, results: [start, start + 1, start + 2, start + 3, start + 4, start + 5, start + 6, start + 7, start + 8, start + 9] } };
    });

    const rows = await fetchAllPages("/api/tickets/?ticket_type=NEW&ordering=-created_at");

    expect(rows).toEqual(Array.from({ length: 30 }, (_, index) => index + 1));
    expect(get).toHaveBeenCalledTimes(3);
    expect(String(get.mock.calls[0][0])).toContain("page_size=100");
    expect(String(get.mock.calls[0][0])).toContain("ticket_type=NEW");
    expect(maxInFlight).toBeGreaterThan(1);
  });

  it("returns a plain list without paging", async () => {
    get.mockResolvedValue({ data: [{ id: 1 }] });
    await expect(fetchAllPages("/api/users/")).resolves.toEqual([{ id: 1 }]);
    expect(get).toHaveBeenCalledTimes(1);
  });

  it("keeps an existing page size when not overwriting", () => {
    expect(withQueryParams("/api/tickets/?page_size=10", { page: "2" })).toBe(
      "/api/tickets/?page_size=10&page=2"
    );
  });
});

import axios from "axios";

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL;


const api = axios.create({
  baseURL: API_BASE_URL,
  withCredentials: true,
  xsrfCookieName: "csrftoken",
  xsrfHeaderName: "X-CSRFToken",
  headers: {
    "Content-Type": "application/json",
  },
});

api.interceptors.response.use(
  (response) => response,
  async (error) => {
    const originalRequest = error.config;
    const url: string = originalRequest?.url || "";

    if (
      error.response &&
      error.response.status === 401 &&
      !originalRequest._retry &&
      !url.includes("/api/auth/login/") &&
      !url.includes("/api/auth/refresh/") &&
      !url.includes("/api/auth/logout/")
    ) {
      originalRequest._retry = true;

      try {
        // Refresh is handled via HttpOnly cookie on the backend.
        await api.post(`/api/auth/refresh/`, {});
        return api(originalRequest);
      } catch (err) {
        // Refresh expired/invalid -> send user to login
        if (window.location.pathname !== "/login") {
          window.dispatchEvent(new Event("auth:unauthorized"));
        }

        return Promise.reject(err);
      }
    }

    return Promise.reject(error);
  }
);

const BULK_PAGE_SIZE = 100;
const PAGE_FETCH_CONCURRENCY = 6;

export function toRelativeApiPath(url: string): string {
  if (!url.startsWith("http")) return url;
  const urlObj = new URL(url);
  return urlObj.pathname + urlObj.search;
}

export function withQueryParams(
  url: string,
  params: Record<string, string>,
  overwrite = false
): string {
  const relative = toRelativeApiPath(url);
  const queryIndex = relative.indexOf("?");
  const path = queryIndex === -1 ? relative : relative.slice(0, queryIndex);
  const search = new URLSearchParams(queryIndex === -1 ? "" : relative.slice(queryIndex + 1));
  for (const [key, value] of Object.entries(params)) {
    if (overwrite || !search.has(key)) search.set(key, value);
  }
  const query = search.toString();
  return query ? `${path}?${query}` : path;
}

async function mapWithConcurrency<T>(
  items: T[],
  limit: number,
  worker: (item: T, index: number) => Promise<void>
) {
  if (items.length === 0) return;
  let cursor = 0;
  const runners = Array.from({ length: Math.min(limit, items.length) }, async () => {
    while (cursor < items.length) {
      const index = cursor;
      cursor += 1;
      await worker(items[index], index);
    }
  });
  await Promise.all(runners);
}

async function fetchRemainingSequentially(results: unknown[], nextUrl: string | null) {
  let cursor = nextUrl;
  while (cursor) {
    const response = await api.get(cursor);
    if (!response.data || !Array.isArray(response.data.results)) break;
    results = results.concat(response.data.results);
    cursor = response.data.next ? toRelativeApiPath(response.data.next) : null;
  }
  return results;
}

export const fetchAllPages = async (url: string) => {
  const firstUrl = withQueryParams(
    url,
    { page: "1", page_size: String(BULK_PAGE_SIZE) },
    true
  );
  const first = await api.get(firstUrl);
  const data = first.data;

  if (Array.isArray(data)) return data;
  if (!data || !Array.isArray(data.results)) return [];

  const firstResults = data.results as unknown[];
  if (!data.next) return firstResults;

  const count = typeof data.count === "number" ? data.count : 0;
  const pageSize = firstResults.length;
  if (count <= 0 || pageSize <= 0) {
    return fetchRemainingSequentially(firstResults, toRelativeApiPath(data.next));
  }

  const totalPages = Math.ceil(count / pageSize);
  if (totalPages <= 1) return firstResults;

  const pageResults: unknown[][] = new Array(totalPages - 1);
  const pageNumbers = Array.from({ length: totalPages - 1 }, (_, index) => index + 2);

  await mapWithConcurrency(pageNumbers, PAGE_FETCH_CONCURRENCY, async (page, index) => {
    const pageUrl = withQueryParams(firstUrl, { page: String(page) }, true);
    const response = await api.get(pageUrl);
    pageResults[index] = Array.isArray(response.data?.results) ? response.data.results : [];
  });

  return firstResults.concat(...pageResults);
};

export default api;

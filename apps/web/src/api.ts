// The only way the web app reaches stored data. The browser never talks to PostgreSQL itself.

export class ApiError extends Error {
  /** HTTP status, or 0 when there was no usable answer (offline, timeout, not JSON). */
  readonly status: number;
  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
  /** The access code is missing or wrong. */
  get auth(): boolean { return this.status === 401 || this.status === 403; }
}

const TIMEOUT_MS = 10_000;

/** Ends with an ApiError, except when `signal` was aborted: then the abort reason is thrown unchanged. */
export async function api<T>(path: string, token: string, signal?: AbortSignal): Promise<T> {
  const timeout = AbortSignal.timeout(TIMEOUT_MS);
  let response: Response;
  try {
    response = await fetch(path, {
      headers: { Authorization: `Bearer ${token}` },
      signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
    });
    if (response.ok) return (await response.json()) as T;
  } catch (error) {
    if (signal?.aborted) throw signal.reason ?? error;
    if (timeout.aborted) throw new ApiError(0, "The server took too long to answer");
    throw new ApiError(0, error instanceof SyntaxError ? "The server sent an answer that could not be read" : "The server could not be reached");
  }
  if (response.status === 401 || response.status === 403) throw new ApiError(response.status, "Access code not accepted");
  if (response.status === 404) throw new ApiError(404, "Not found");
  throw new ApiError(response.status, `The server answered with error ${response.status}`);
}

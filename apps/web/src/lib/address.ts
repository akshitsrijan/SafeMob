/** Turns what a person types ("192.168.1.50") into the address of the car's stream ("ws://192.168.1.50:8766"). */
export function readAddress(typed: string): string {
  let text = typed.trim();
  if (!text) return "";
  if (!/^[a-z]+:\/\//i.test(text)) text = `ws://${text}`;
  const url = new URL(text);
  if (url.protocol !== "ws:" && url.protocol !== "wss:") throw new Error("Not a WebSocket address");
  if (!url.port && url.protocol === "ws:") url.port = "8766";
  return `${url.protocol}//${url.host}`;
}

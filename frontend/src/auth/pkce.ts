/** PKCE (RFC 7636, S256) and random values, with WebCrypto only. */

export function base64UrlEncode(bytes: Uint8Array): string {
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

/** A random URL-safe string carrying `byteLength` bytes of entropy from the CSPRNG. */
export function randomToken(byteLength = 32): string {
  if (!Number.isInteger(byteLength) || byteLength < 16 || byteLength > 96) {
    throw new RangeError("byteLength must be between 16 and 96");
  }
  const bytes = new Uint8Array(byteLength);
  crypto.getRandomValues(bytes);
  return base64UrlEncode(bytes);
}

const VERIFIER = /^[A-Za-z0-9\-._~]{43,128}$/;

/** A code verifier: 32 random bytes, 43 characters, within RFC 7636's 43 to 128. */
export function createCodeVerifier(): string {
  return randomToken(32);
}

export function isValidCodeVerifier(value: string): boolean {
  return VERIFIER.test(value);
}

/** BASE64URL(SHA256(ASCII(verifier))). The plain method is never used. */
export async function codeChallengeS256(verifier: string): Promise<string> {
  if (!isValidCodeVerifier(verifier)) throw new RangeError("invalid code verifier");
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier));
  return base64UrlEncode(new Uint8Array(digest));
}

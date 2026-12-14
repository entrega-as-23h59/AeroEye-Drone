const validRefreshTokens = new Set<string>(["Token123"]);

Bun.serve({
  port: 3031,
  async fetch(req) {
    const url = new URL(req.url);

    if (req.method === "POST" && url.pathname === "/auth/refresh") {
      try {
        const body = await req.json();
        const incomingToken = body?.refresh_token;

        if (!incomingToken || !validRefreshTokens.has(incomingToken)) {
          console.log(`[401] Rejected refresh token: "${incomingToken}"`);
          return Response.json({ error: "Invalid or revoked refresh token" }, { status: 401 });
        }

        // Rotate: invalidate old refresh token and issue new pair
        validRefreshTokens.delete(incomingToken);
        const newAccessToken = `access_${crypto.randomUUID()}`;
        const newRefreshToken = `refresh_${crypto.randomUUID()}`;
        validRefreshTokens.add(newRefreshToken);

        console.log(`[200] Rotated token -> new refresh_token: ${newRefreshToken}`);

        return Response.json({
          access_token: newAccessToken,
          refresh_token: newRefreshToken,
          expires_in: 900,
        });
      } catch {
        return Response.json({ error: "Invalid JSON body" }, { status: 400 });
      }
    }

    return new Response("Not Found", { status: 404 });
  },
});

console.log("Mock Auth Server running at http://localhost:3031");
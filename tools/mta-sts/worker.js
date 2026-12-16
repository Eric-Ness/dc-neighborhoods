// Serves the MTA-STS policy (RFC 8461) for every mta-sts.<zone> hostname in wrangler.jsonc. Those zones receive mail
// through Cloudflare Email Routing, so one policy fits them all: deliver only over verified TLS to *.mx.cloudflare.net.
// Deploy: npx --yes wrangler@4.156.0 deploy -c tools/mta-sts/wrangler.jsonc   (then tools/cloudflare-mail-hardening.py
// adds each zone's _mta-sts TXT record once its policy answers).
const POLICY = 'version: STSv1\nmode: enforce\nmx: *.mx.cloudflare.net\nmax_age: 604800\n';

export default {
  fetch(request) {
    const url = new URL(request.url);
    const headers = { 'strict-transport-security': 'max-age=31536000', 'x-content-type-options': 'nosniff' };
    if (url.pathname === '/.well-known/mta-sts.txt') {
      return new Response(POLICY, { headers: { ...headers, 'content-type': 'text/plain; charset=utf-8', 'cache-control': 'max-age=3600' } });
    }
    return new Response('Not found', { status: 404, headers });
  },
};

import { sveltekit } from '@sveltejs/kit/vite';
import { defineConfig } from 'vite';

// Local dev: mirror Caddy's split between the SvelteKit page and the speech
// gateway. Only `/voice` WebSocket upgrades go to the gateway; normal page
// requests for /voice (and /voice-pcm-worklet.js) stay with SvelteKit.
const voiceGatewayDevUrl = process.env.VOICE_GATEWAY_DEV_URL ?? 'http://127.0.0.1:8001';

export default defineConfig({
  plugins: [sveltekit()],
  server: {
    // Let the voice-gateway container reach this dev server as host.docker.internal.
    allowedHosts: ['host.docker.internal', 'localhost', '127.0.0.1'],
    proxy: {
      '/voice': {
        target: voiceGatewayDevUrl,
        ws: true,
        changeOrigin: true,
        bypass(req) {
          if ((req.headers.upgrade ?? '').toLowerCase() !== 'websocket') return req.url ?? '/';
        }
      }
    }
  },
  // Pi Durable, pi-ai, and jiti must stay real Node ESM packages at runtime:
  // they load storage drivers, model providers, and workspace extensions from disk.
  // pi-codemode (QuickJS worker + wasm on disk) and @pydantic/monty (native binding
  // + worker binary) likewise must not be bundled into the server chunks.
  ssr: {
    external: [
      '@earendil-works/pi-durable',
      '@earendil-works/pi-ai',
      '@earendil-works/pi-codemode',
      '@earendil-works/chord',
      '@earendil-works/pi-schema',
      '@pydantic/monty',
      'jiti'
    ]
  }
});

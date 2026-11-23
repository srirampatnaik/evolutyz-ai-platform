'use strict';
// Container healthcheck: the Playwright server accepts TCP connections on its port (loopback only; nothing leaves).
const net = require('net');
const socket = net.connect({ host: '127.0.0.1', port: Number(process.env.RENDERER_PORT || 3000) });
socket.setTimeout(3000);
socket.on('connect', () => { socket.destroy(); process.exit(0); });
socket.on('error', () => process.exit(1));
socket.on('timeout', () => process.exit(1));

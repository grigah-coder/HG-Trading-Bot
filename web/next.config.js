/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  devIndicators: false,
  // Arena previews are proxied under a dynamically assigned e2b.app host.
  allowedDevOrigins: ['*.e2b.app', '127.0.0.1'],
};

module.exports = nextConfig;

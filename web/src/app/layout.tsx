import type { Metadata } from 'next';
import './globals.css';

export const metadata: Metadata = {
  title: 'HG Trading Bot',
  description: 'لوحة تداول HG — بوت التداول الافتراضي',
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html lang="ar" dir="rtl">
      <body>{children}</body>
    </html>
  );
}

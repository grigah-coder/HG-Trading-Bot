'use client';

/** Bot control & status view (start/stop/pause, committee toggle). */
export default function BotView() {
  return (
    <div>
      <div className="card">
        <div className="card-title">البوت</div>
        <div className="kpi-strip">
          <div className="kpi">
            <div className="kpi-label">الوضع</div>
            <div className="kpi-value" style={{ fontSize: 14 }}>قيد التشغيل</div>
          </div>
          <div className="kpi">
            <div className="kpi-label">الدورة</div>
            <div className="kpi-value">1M</div>
          </div>
          <div className="kpi">
            <div className="kpi-label">الاختبار</div>
            <div className="kpi-value" style={{ fontSize: 14 }}>TESTNET</div>
          </div>
        </div>
        <div className="notice">
          عناصر التحكم (بدء/إيقاف/إيقاف مؤقت، وتبديل لجنة التحليل) تتطلب
          توصيل الـ API الخاص بالبوت. عند التفعيل، ستظهر هنا أزرار التحكم
          المباشرة.
        </div>
      </div>

      <div className="section-head">المراقبة</div>
      <div className="card">
        <div className="card-title">المراقبة الآنية</div>
        <div className="trade-price-line">
          <span>حالة البيانات</span>
          <span className="dim">حديثة</span>
        </div>
        <div className="trade-price-line">
          <span>آخر إشارة</span>
          <span className="dim">انتظار تقاطع</span>
        </div>
        <div className="trade-price-line">
          <span>أخطاء الجلسة</span>
          <span className="dim">0</span>
        </div>
      </div>
    </div>
  );
}

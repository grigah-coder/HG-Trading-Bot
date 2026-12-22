// +------------------------------------------------------------------+
//|                                              ExportUSDEvents.mq5   |
//| Export high-impact USD economic-calendar events to CSV + DST check |
//| Compile in MetaEditor, then run on a DEMO chart.                   |
// +------------------------------------------------------------------+
#property copyright "Trading Bot"
#property link      ""
#property version   "1.00"
#property script_show_inputs

// Inputs
input string   OutFile      = "USD_high_impact_events.csv"; // CSV output (Terminal Files/ folder)
input datetime FromDate     = D'2018-01-01 00:00';         // export from (terminal/server time)
input datetime ToDate       = D'2026-11-30 23:59';         // export to   (terminal/server time)
input ulong    ImpactFilter = CALENDAR_IMPACT_HIGH;         // high impact only

// -------------------------------------------------------------------
// OnStart
// -------------------------------------------------------------------
void OnStart()
   {
   Print("=== ExportUSDEvents.mq5 ===");
   Print("Terminal build: ", TerminalInfoString(TERMINAL_BUILD));
   Print("Terminal company: ", TerminalInfoString(TERMINAL_COMPANY));
   Print("Terminal name:    ", TerminalInfoString(TERMINAL_NAME));

   // ---- Timezone / DST check ----
   long timeGMT   = TimeGMT();          // UTC
   long timeLocal = TimeLocal();        // terminal (server) local time
   long timeNow   = TimeCurrent();      // current server time
   bool dst       = TimeDaylightSavings();
   Print("TimeGMT   (UTC): ", TimeToString(timeGMT, TIME_DATE|TIME_MINUTES|TIME_SECONDS));
   Print("TimeLocal (server local): ", TimeToString(timeLocal, TIME_DATE|TIME_MINUTES|TIME_SECONDS));
   Print("TimeCurrent (server now): ", TimeToString(timeNow, TIME_DATE|TIME_MINUTES|TIME_SECONDS));
   Print("TimeDaylightSavings (DST active): ", dst);
   Print("Server->UTC offset (hours): ", (timeGMT - timeLocal) / 3600.0);
   Print("WARNING: confirm broker server timezone (often EET/GMT+2 or GMT+2+DST).");
   Print("XAUUSD candles use server time; convert to UTC for backtest alignment.");

   // ---- Resolve USD country id ----
   int usd_country_id = -1;
   for(long cid = 0; cid < 5000; cid++)
      {
      CalendarCountry country;
      if(CalendarCountry(cid, country))
         {
         if(StringFind(country.name, "USA") >= 0 ||
            StringFind(country.name, "United States") >= 0 ||
            StringCompare(country.code, "US", 0) == 0)
            {
            usd_country_id = (int)cid;
            Print("USD country id = ", usd_country_id, " code=", country.code, " name=", country.name);
            break;
            }
         }
      }
   if(usd_country_id < 0)
      {
      Print("ERROR: could not resolve USD country id.");
      return;
      }

   // ---- Filter: high impact + USD country ----
   ulong filter[];
   ArrayResize(filter, 1);
   filter[0] = ImpactFilter;   // CALENDAR_IMPACT_HIGH

   int country_ids[];
   ArrayResize(country_ids, 1);
   country_ids[0] = usd_country_id;

   int event_ids[];            // empty => all events for the country/impact

   // ---- Fetch history ----
   // NOTE: exact MQL5 Calendar API signatures must be verified against the
   // installed terminal build in MetaEditor. CalendarValueHistory returns a
   // long count; per-record access (CalendarValueById / indexed) may differ
   // by build. Adjust the block below if it fails to compile.
   long count = CalendarValueHistory(FromDate, ToDate, filter, country_ids, event_ids);
   Print("CalendarValueHistory count: ", count);
   if(count <= 0)
      {
      Print("No high-impact USD events in range.");
      return;
      }

   // ---- Write CSV ----
   int handle = FileOpen(OutFile, FILE_CSV|FILE_WRITE|FILE_COMMON, ",");
   if(handle == INVALID_HANDLE)
      {
      Print("ERROR: cannot open ", OutFile, " (error ", GetLastError(), ").");
      return;
      }

   FileWrite(handle, "timestamp_utc", "server_time", "country", "event_id", "event", "impact",
             "actual", "forecast", "previous", "revised", "period");

   long written = 0;
   for(long i = 0; i < count; i++)
      {
      CalendarValue value;
      // TODO(MT5): replace CalendarValueById(i, value) with the correct
      // per-record accessor for this terminal build if it does not compile.
      if(!CalendarValueById((ulong)i, value))
         continue;

      if(value.country != usd_country_id) continue;
      if(value.impact != ImpactFilter)    continue;

      datetime server_ts = (datetime)value.time;
      // Approximate UTC = server_time - (UTC - server_local). Verify offset
      // against your broker's documented server timezone.
      datetime utc_ts = server_ts - (timeGMT - timeLocal);

      FileWrite(handle,
                TimeToString(utc_ts, TIME_DATE|TIME_MINUTES|TIME_SECONDS),
                TimeToString(server_ts, TIME_DATE|TIME_MINUTES|TIME_SECONDS),
                "USD",
                value.event,
                EventName(value.event),
                ImpactName(value.impact),
                NormalizeDouble(value.actual, 4),
                NormalizeDouble(value.forecast, 4),
                NormalizeDouble(value.previous, 4),
                NormalizeDouble(value.revised, 4),
                value.period
                );
      written++;
      }

   FileClose(handle);
   Print("Wrote ", written, " high-impact USD events to ", OutFile);
   Print("=== done ===");
   }

// -------------------------------------------------------------------
// Helpers
// -------------------------------------------------------------------
string EventName(int event_id)
   {
   CalendarEvent ev;
   if(CalendarEvent(event_id, ev))
      return ev.name;
   return "";
   }

string ImpactName(ulong impact)
   {
   switch(impact)
      {
      case CALENDAR_IMPACT_NONE:       return "none";
      case CALENDAR_IMPACT_LOW:        return "low";
      case CALENDAR_IMPACT_MODERATE:   return "moderate";
      case CALENDAR_IMPACT_HIGH:       return "high";
      default:                         return "unknown(" + IntegerToString(impact) + ")";
      }
   }

// +------------------------------------------------------------------+

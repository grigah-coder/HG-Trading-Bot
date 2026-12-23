// +------------------------------------------------------------------+
//|                                              ExportUSDEvents.mq5   |
//| Export high-impact USD economic-calendar events to a TSV file.    |
//|                                                                   |
//| The Python MetaTrader5 package has NO calendar API, so this       |
//| script (run inside the terminal on a DEMO chart) is how the bot   |
//| obtains calendar events — past values for backtests and future    |
//| scheduled releases for the live news blackout. Re-run it about    |
//| weekly with ToDate a couple of weeks ahead so future releases     |
//| are present in the file the bot reads (NEWS_EVENTS_FILE).         |
//|                                                                   |
//| Compile in MetaEditor first. This file was rewritten against the  |
//| documented MQL5 calendar API (MqlCalendarValue,                   |
//| CalendarValueHistory with an importance filter,                   |
//| CalendarEventById) but could not be compiled in the environment   |
//| it was written in — verify the CalendarValueHistory overload     |
//| against your terminal build in MetaEditor before relying on it.   |
// +------------------------------------------------------------------+
#property copyright "HG Trading Bot"
#property link      ""
#property version   "2.00"
#property script_show_inputs

// Inputs
input string   OutFile                = "USD_high_impact_events.csv"; // TSV output (Common Files folder)
input datetime FromDate               = D'2018-01-01 00:00';          // export from (broker server time)
input datetime ToDate                 = D'2026-11-30 23:59';          // export to (broker server time; may be future)
input double   ServerStandardOffsetHrs = 2.0;                         // server UTC offset in winter (EET = 2)
input bool     UseEuropeanDst         = true;                         // DST: last Sun Mar -> last Sun Oct
input double   DstExtraHours          = 1.0;                          // extra offset during DST

//+------------------------------------------------------------------+
//| DST helpers (European rule, server wall-clock comparisons).      |
//| Accurate except within ~1 hour of a transition instant.          |
//+------------------------------------------------------------------+
int LastSundayOfMonth(int year, int month, int last_day)
  {
   datetime dt = D'1970.01.01';
   MqlDateTime tm;
   tm.year  = year;
   tm.mon   = month;
   tm.day   = last_day;
   tm.hour  = 3;
   tm.min   = 0;
   tm.sec   = 0;
   dt = StructToTime(tm);
   // MqlDateTime.day_of_week: 0=Sunday .. 6=Saturday
   TimeToStruct(dt, tm);
   dt -= tm.day_of_week * 86400;
   return (int)tm.day - tm.day_of_week;
  }

long ServerOffsetSeconds(datetime server_time)
  {
   long standard = (long)(ServerStandardOffsetHrs * 3600.0);
   if(!UseEuropeanDst)
      return standard;
   MqlDateTime tm;
   TimeToStruct(server_time, tm);
   int last_sun_mar = LastSundayOfMonth(tm.year, 3, 31);
   int last_sun_oct = LastSundayOfMonth(tm.year, 10, 31);
   MqlDateTime start_tm, end_tm;
   start_tm.year = tm.year; start_tm.mon = 3;  start_tm.day = last_sun_mar;
   start_tm.hour = 3; start_tm.min = 0; start_tm.sec = 0;
   end_tm.year   = tm.year; end_tm.mon = 10; end_tm.day = last_sun_oct;
   end_tm.hour   = 3; end_tm.min = 0; end_tm.sec = 0;
   datetime dst_start = StructToTime(start_tm);
   datetime dst_end   = StructToTime(end_tm);
   if(server_time >= dst_start && server_time < dst_end)
      return standard + (long)(DstExtraHours * 3600.0);
   return standard;
  }

datetime ServerToUtc(datetime server_time)
  {
   // UTC = server time - (server offset from UTC). The previous version
   // subtracted a PC-local offset with the wrong sign; the offset here is
   // computed for the event's own date so DST is handled historically.
   return server_time - (datetime)ServerOffsetSeconds(server_time);
  }

string ImpactName(ulong impact)
  {
   switch(impact)
     {
      case CALENDAR_IMPACT_NONE:     return "none";
      case CALENDAR_IMPACT_LOW:      return "low";
      case CALENDAR_IMPACT_MODERATE: return "moderate";
      case CALENDAR_IMPACT_HIGH:     return "high";
      default:                       return "unknown";
     }
  }

string EventName(ulong event_id)
  {
   MqlCalendarEvent event;
   if(CalendarEventById(event_id, event))
      return event.name;
   return "";
  }

string Clean(string text)
  {
   StringReplace(text, "\t", " ");
   StringReplace(text, "\r", " ");
   StringReplace(text, "\n", " ");
   return text;
  }

//+------------------------------------------------------------------+
//| OnStart                                                          |
//+------------------------------------------------------------------+
void OnStart()
  {
   Print("=== ExportUSDEvents.mq5 ===");
   Print("Terminal build: ", TerminalInfoString(TERMINAL_BUILD));
   Print("Terminal name:  ", TerminalInfoString(TERMINAL_NAME));

   // ---- Server-time sanity check (sign matters) ----
   // offset = server_now - UTC_now. Compare with the configured rule
   // evaluated at server_now; warn loudly on a mismatch.
   long actual_offset = (long)(TimeCurrent() - TimeGMT());
   long expected_now  = ServerOffsetSeconds(TimeCurrent());
   Print("Server offset from UTC now: actual ", actual_offset / 3600.0,
         "h, configured rule ", expected_now / 3600.0, "h");
   if(actual_offset != expected_now)
      Print("WARNING: configured ServerStandardOffsetHrs/UseEuropeanDst do "
            "not match the live server offset. Fix the inputs — historical "
            "UTC conversion depends on them.");

   // ---- Fetch high-impact USD calendar values ----
   // Importance-filter overload of CalendarValueHistory. Empty country /
   // event arrays mean "all"; USD is enforced by the currency post-filter.
   ulong importance_filter[1];
   importance_filter[0] = CALENDAR_IMPACT_HIGH;
   int country_ids[];
   int event_ids[];

   MqlCalendarValue values[];
   int total = CalendarValueHistory(values, FromDate, ToDate,
                                    importance_filter, country_ids, event_ids);
   // CalendarValueHistory returns the number of values (a negative value
   // with GetLastError() set means the call failed, e.g. wrong overload
   // for this terminal build).
   if(total < 0)
     {
      Print("ERROR: CalendarValueHistory failed with error ", GetLastError(),
            ". Verify the overload signature in MetaEditor for this build.");
      return;
     }
   Print("CalendarValueHistory returned ", total, " values.");

   // ---- Write TSV (tab-separated; event names may contain commas) ----
   int handle = FileOpen(OutFile, FILE_WRITE | FILE_TXT | FILE_COMMON | FILE_ANSI);
   if(handle == INVALID_HANDLE)
     {
      Print("ERROR: cannot open ", OutFile, " (error ", GetLastError(), ").");
      return;
     }

   FileWrite(handle,
             "timestamp_utc\tserver_time\tcountry_id\tcurrency\tevent_id\t"
             "event\timpact\tactual\tforecast\tprevious\trevised\tperiod");

   long written = 0;
   for(int i = 0; i < total; i++)
     {
      MqlCalendarValue value = values[i];
      if(value.impact != CALENDAR_IMPACT_HIGH)
         continue;
      if(StringCompare(value.currency, "USD", false) != 0)
         continue;

      datetime server_ts = value.time;
      datetime utc_ts    = ServerToUtc(server_ts);

      string line = StringFormat(
         "%s\t%s\t%d\t%s\t%I64u\t%s\t%s\t%f\t%f\t%f\t%f\t%s",
         TimeToString(utc_ts, TIME_DATE | TIME_MINUTES | TIME_SECONDS),
         TimeToString(server_ts, TIME_DATE | TIME_MINUTES | TIME_SECONDS),
         value.country_id,
         value.currency,
         value.event_id,
         Clean(EventName(value.event_id)),
         ImpactName(value.impact),
         value.actual,
         value.forecast,
         value.previous,
         value.revised,
         Clean(value.period));
      FileWrite(handle, line);
      written++;
     }

   FileClose(handle);
   Print("Wrote ", written, " high-impact USD events to ", OutFile);
   Print("Copy the file into the bot's NEWS_EVENTS_FILE path and do not "
         "commit it if it embeds broker/account specifics (it should not).");
   Print("=== done ===");
  }
//+------------------------------------------------------------------+

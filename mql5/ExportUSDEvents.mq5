// +------------------------------------------------------------------+
//|                                              ExportUSDEvents.mq5   |
//| Export high-impact USD economic-calendar events to a TSV file.    |
//|                                                                   |
//| The Python MetaTrader5 package has NO calendar API, so this       |
//| script (run inside the terminal on a DEMO chart) is how the bot   |
//| obtains calendar events — past values for backtests and future    |
//| scheduled releases for the live news blackout. Re-run it about    |
//| weekly: with ToDate left at 0 it exports DaysAhead days ahead, so |
//| future releases are in the file the bot reads (NEWS_EVENTS_FILE). |
//|                                                                   |
//| Compile in MetaEditor first. Importance and name belong to the    |
//| event (MqlCalendarEvent), not to the value, and                   |
//| CalendarValueHistory filters by currency, not by importance. This |
//| follows the published MQL5 reference but has not been compiled    |
//| where it was written: MetaEditor's result is the final word.      |
// +------------------------------------------------------------------+
#property copyright "HG Trading Bot"
#property link      ""
#property version   "2.00"
#property script_show_inputs

// Inputs
input string   OutFile                = "USD_high_impact_events.csv"; // TSV output (Common Files folder)
input datetime FromDate               = D'2018-01-01 00:00';          // export from (broker server time)
input datetime ToDate                 = 0;                            // export to (broker server time); 0 = DaysAhead from now
input int      DaysAhead              = 21;                           // future days to include when ToDate is 0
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

// ISO date (2026-12-23 13:30:00); TimeToString alone writes 2026.12.23.
string Stamp(datetime moment)
  {
   string text = TimeToString(moment, TIME_DATE | TIME_MINUTES | TIME_SECONDS);
   StringReplace(text, ".", "-");
   return text;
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
   Print("Terminal build: ", TerminalInfoInteger(TERMINAL_BUILD));
   Print("Terminal name:  ", TerminalInfoString(TERMINAL_NAME));

   // ---- Server-time sanity check (sign matters) ----
   // offset = server_now - UTC_now. Compare with the configured rule
   // evaluated at server_now; warn loudly on a mismatch.
   // TimeCurrent() is the time of the last tick, so it lags the clock, and
   // by hours on a closed market. TimeTradeServer() keeps running; rounding
   // to half an hour removes the remaining seconds of clock difference.
   datetime server_now = TimeTradeServer();
   long actual_offset  = (long)MathRound((double)(server_now - TimeGMT()) / 1800.0) * 1800;
   long expected_now   = ServerOffsetSeconds(server_now);
   Print("Server offset from UTC now: actual ", actual_offset / 3600.0,
         "h, configured rule ", expected_now / 3600.0, "h");
   if(actual_offset != expected_now)
      Print("WARNING: configured ServerStandardOffsetHrs/UseEuropeanDst do "
            "not match the live server offset. Fix the inputs — historical "
            "UTC conversion depends on them.");

   // ---- Fetch USD calendar values ----
   datetime to_date = ToDate;
   if(to_date == 0)
      to_date = TimeTradeServer() + DaysAhead * 86400;

   MqlCalendarValue values[];
   ResetLastError();
   CalendarValueHistory(values, FromDate, to_date, NULL, "USD");
   int total      = ArraySize(values);
   int last_error = GetLastError();
   if(total == 0)
     {
      Print("ERROR: CalendarValueHistory returned nothing (error ", last_error,
            "). Nothing was written.");
      return;
     }
   Print("CalendarValueHistory returned ", total, " USD values.");

   // ---- Write TSV (tab-separated; event names may contain commas) ----
   int handle = FileOpen(OutFile, FILE_WRITE | FILE_TXT | FILE_COMMON | FILE_ANSI);
   if(handle == INVALID_HANDLE)
     {
      Print("ERROR: cannot open ", OutFile, " (error ", GetLastError(), ").");
      return;
     }

   FileWrite(handle,
             "timestamp_utc\tserver_time\tcurrency\tevent_id\t"
             "event\timpact\tactual\tforecast\tprevious");

   long     written     = 0;
   datetime last_server = 0;
   for(int i = 0; i < total; i++)
     {
      MqlCalendarEvent event;
      if(!CalendarEventById(values[i].event_id, event))
         continue;
      if(event.importance != CALENDAR_IMPORTANCE_HIGH)
         continue;

      datetime server_ts = values[i].time;
      datetime utc_ts    = ServerToUtc(server_ts);

      // DoubleToString of an unset value prints "nan"; the bot ignores it.
      string line = Stamp(utc_ts) + "\t" + Stamp(server_ts) + "\tUSD\t"
                    + IntegerToString((long)values[i].event_id) + "\t"
                    + Clean(event.name) + "\thigh\t"
                    + DoubleToString(values[i].GetActualValue(), 4) + "\t"
                    + DoubleToString(values[i].GetForecastValue(), 4) + "\t"
                    + DoubleToString(values[i].GetPreviousValue(), 4);
      FileWrite(handle, line);
      last_server = MathMax(last_server, server_ts);
      written++;
     }

   FileClose(handle);
   Print("Wrote ", written, " high-impact USD events to ", OutFile,
         "; the last one is at ", Stamp(last_server), " server time.");
   if(last_server <= TimeTradeServer())
      Print("WARNING: no future events in the file. The bot refuses new "
            "entries until an export includes upcoming releases.");
   Print("Copy the file into the bot's NEWS_EVENTS_FILE path and do not "
         "commit it if it embeds broker/account specifics (it should not).");
   Print("=== done ===");
  }
//+------------------------------------------------------------------+

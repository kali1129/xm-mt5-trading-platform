#ifndef __XM_BRIDGE_COMMON_MQH__
#define __XM_BRIDGE_COMMON_MQH__

struct BridgeBar
  {
   string timestamp;
   int    timestamp_epoch;
   double open;
   double high;
   double low;
   double close;
   double volume;
  };

struct BridgePosition
  {
   long   ticket;
   string symbol;
   string direction;
   double volume;
   double open_price;
   double stop_loss;
   bool   has_stop_loss;
   double take_profit;
   bool   has_take_profit;
   double profit;
  };

struct BridgeDecision
  {
   string schema_version;
   string message_type;
   string message_id;
   string decision_id;
   string state_message_id;
   string created_at;
   int    created_at_epoch;
   string symbol;
   string timeframe;
   string action;
   double stop_loss;
   bool   has_stop_loss;
   double take_profit;
   bool   has_take_profit;
   double risk_pct;
   int    valid_for_seconds;
   string reason_codes[];
   string confidence_json;
  };

string BridgeTrim(string value)
  {
   StringTrimLeft(value);
   StringTrimRight(value);
   return value;
  }

string BridgeBool(bool value)
  {
   if(value)
      return "true";
   return "false";
  }

string BridgeJsonEscape(string value)
  {
   string result = "";
   int length = StringLen(value);
   for(int index = 0; index < length; index++)
     {
      ushort ch = StringGetCharacter(value, index);
      if(ch == 34)
         result += "\\\"";
      else if(ch == 92)
         result += "\\\\";
      else if(ch == 10)
         result += "\\n";
      else if(ch == 13)
         result += "\\r";
      else if(ch == 9)
         result += "\\t";
      else
         result += ShortToString((short)ch);
     }
   return result;
  }

string BridgeIsoUtc(datetime value)
  {
   MqlDateTime parts;
   TimeToStruct(value, parts);
   return StringFormat(
      "%04d-%02d-%02dT%02d:%02d:%02dZ",
      parts.year,
      parts.mon,
      parts.day,
      parts.hour,
      parts.min,
      parts.sec
   );
  }

string BridgeCompactUtc(datetime value)
  {
   MqlDateTime parts;
   TimeToStruct(value, parts);
   return StringFormat(
      "%04d%02d%02dT%02d%02d%02dZ",
      parts.year,
      parts.mon,
      parts.day,
      parts.hour,
      parts.min,
      parts.sec
   );
  }

string BridgeMessageId(string prefix)
  {
   return StringFormat("%s-%s-%d", prefix, BridgeCompactUtc(TimeGMT()), GetTickCount());
  }

bool BridgeReadTextFile(string file_name, string &content)
  {
   content = "";
   int handle = FileOpen(file_name, FILE_READ | FILE_TXT | FILE_ANSI);
   if(handle == INVALID_HANDLE)
      return false;

   while(!FileIsEnding(handle))
     {
      content += FileReadString(handle);
      if(!FileIsEnding(handle))
         content += "\n";
     }
   FileClose(handle);
   return true;
  }

bool BridgeWriteTextFile(string file_name, string content)
  {
   int handle = FileOpen(file_name, FILE_WRITE | FILE_TXT | FILE_ANSI);
   if(handle == INVALID_HANDLE)
      return false;
   FileWriteString(handle, content);
   FileClose(handle);
   return true;
  }

bool BridgeAppendLine(string file_name, string line)
  {
   int handle = FileOpen(file_name, FILE_READ | FILE_WRITE | FILE_TXT | FILE_ANSI);
   if(handle == INVALID_HANDLE)
      handle = FileOpen(file_name, FILE_WRITE | FILE_TXT | FILE_ANSI);
   if(handle == INVALID_HANDLE)
      return false;
   FileSeek(handle, 0, SEEK_END);
   FileWriteString(handle, line + "\n");
   FileClose(handle);
   return true;
  }

int BridgeSkipWhitespace(string json, int start_index)
  {
   int index = start_index;
   int length = StringLen(json);
   while(index < length)
     {
      ushort ch = StringGetCharacter(json, index);
      if(ch != 32 && ch != 9 && ch != 10 && ch != 13)
         break;
      index++;
     }
   return index;
  }

int BridgeFindStringEnd(string json, int start_index)
  {
   int length = StringLen(json);
   for(int index = start_index + 1; index < length; index++)
     {
      ushort ch = StringGetCharacter(json, index);
      ushort prev = 0;
      if(index > 0)
         prev = StringGetCharacter(json, index - 1);
      if(ch == 34 && prev != 92)
         return index;
     }
   return -1;
  }

int BridgeFindClosingToken(string json, int start_index, ushort open_char, ushort close_char)
  {
   int depth = 0;
   bool in_string = false;
   int length = StringLen(json);

   for(int index = start_index; index < length; index++)
     {
      ushort ch = StringGetCharacter(json, index);
      ushort prev = 0;
      if(index > 0)
         prev = StringGetCharacter(json, index - 1);

      if(ch == 34 && prev != 92)
        {
         in_string = !in_string;
         continue;
        }
      if(in_string)
         continue;
      if(ch == open_char)
         depth++;
      else if(ch == close_char)
        {
         depth--;
         if(depth == 0)
            return index;
        }
     }
   return -1;
  }

bool BridgeJsonRawValue(string json, string key, string &value)
  {
   value = "";
   string needle = "\"" + key + "\"";
   int key_pos = StringFind(json, needle, 0);
   if(key_pos < 0)
      return false;

   int colon_pos = StringFind(json, ":", key_pos + StringLen(needle));
   if(colon_pos < 0)
      return false;

   int value_start = BridgeSkipWhitespace(json, colon_pos + 1);
   if(value_start >= StringLen(json))
      return false;

   ushort first = StringGetCharacter(json, value_start);
   if(first == 34)
     {
      int string_end = BridgeFindStringEnd(json, value_start);
      if(string_end < 0)
         return false;
      value = StringSubstr(json, value_start + 1, string_end - value_start - 1);
      return true;
     }

   if(first == 123)
     {
      int object_end = BridgeFindClosingToken(json, value_start, 123, 125);
      if(object_end < 0)
         return false;
      value = StringSubstr(json, value_start, object_end - value_start + 1);
      return true;
     }

   if(first == 91)
     {
      int array_end = BridgeFindClosingToken(json, value_start, 91, 93);
      if(array_end < 0)
         return false;
      value = StringSubstr(json, value_start, array_end - value_start + 1);
      return true;
     }

   int length = StringLen(json);
   int value_end = value_start;
   while(value_end < length)
     {
      ushort ch = StringGetCharacter(json, value_end);
      if(ch == 44 || ch == 125 || ch == 93)
         break;
      value_end++;
     }
   value = BridgeTrim(StringSubstr(json, value_start, value_end - value_start));
   return true;
  }

bool BridgeJsonString(string json, string key, string &value)
  {
   return BridgeJsonRawValue(json, key, value);
  }

bool BridgeJsonDouble(string json, string key, double &value)
  {
   string raw = "";
   if(!BridgeJsonRawValue(json, key, raw))
      return false;
   if(raw == "null" || raw == "")
      return false;
   value = StringToDouble(raw);
   return true;
  }

bool BridgeJsonInt(string json, string key, int &value)
  {
   string raw = "";
   if(!BridgeJsonRawValue(json, key, raw))
      return false;
   if(raw == "null" || raw == "")
      return false;
   value = (int)StringToInteger(raw);
   return true;
  }

bool BridgeJsonBool(string json, string key, bool &value)
  {
   string raw = "";
   if(!BridgeJsonRawValue(json, key, raw))
      return false;
   raw = BridgeTrim(raw);
   value = (raw == "true" || raw == "1");
   return true;
  }

bool BridgeJsonStringArray(string json, string key, string &values[])
  {
   ArrayResize(values, 0);
   string raw = "";
   if(!BridgeJsonRawValue(json, key, raw))
      return false;
   if(StringLen(raw) < 2)
      return false;

   int length = StringLen(raw);
   int index = 1;
   while(index < length - 1)
     {
      index = BridgeSkipWhitespace(raw, index);
      if(index >= length - 1)
         break;
      if(StringGetCharacter(raw, index) != 34)
        {
         index++;
         continue;
        }
      int end_index = BridgeFindStringEnd(raw, index);
      if(end_index < 0)
         return false;
      int next_slot = ArraySize(values);
      ArrayResize(values, next_slot + 1);
      values[next_slot] = StringSubstr(raw, index + 1, end_index - index - 1);
      index = end_index + 1;
     }
   return true;
  }

bool BridgeParseDecision(string json, BridgeDecision &decision, string &error_message)
  {
   error_message = "";
   decision.has_stop_loss = false;
   decision.has_take_profit = false;
   ArrayResize(decision.reason_codes, 0);

   if(!BridgeJsonString(json, "schema_version", decision.schema_version))
     {
      error_message = "Missing schema_version.";
      return false;
     }
   if(!BridgeJsonString(json, "message_type", decision.message_type) || decision.message_type != "decision")
     {
      error_message = "Invalid message_type.";
      return false;
     }
   if(!BridgeJsonString(json, "message_id", decision.message_id))
     {
      error_message = "Missing message_id.";
      return false;
     }
   if(!BridgeJsonString(json, "decision_id", decision.decision_id))
     {
      error_message = "Missing decision_id.";
      return false;
     }
   BridgeJsonString(json, "state_message_id", decision.state_message_id);
   BridgeJsonString(json, "created_at", decision.created_at);
   if(!BridgeJsonInt(json, "created_at_epoch", decision.created_at_epoch))
     {
      error_message = "Missing created_at_epoch.";
      return false;
     }
   if(!BridgeJsonString(json, "symbol", decision.symbol))
     {
      error_message = "Missing symbol.";
      return false;
     }
   if(!BridgeJsonString(json, "timeframe", decision.timeframe))
     {
      error_message = "Missing timeframe.";
      return false;
     }
   if(!BridgeJsonString(json, "action", decision.action))
     {
      error_message = "Missing action.";
      return false;
     }
   if(BridgeJsonDouble(json, "stop_loss", decision.stop_loss))
      decision.has_stop_loss = true;
   if(BridgeJsonDouble(json, "take_profit", decision.take_profit))
      decision.has_take_profit = true;
   if(!BridgeJsonDouble(json, "risk_pct", decision.risk_pct))
     {
      error_message = "Missing risk_pct.";
      return false;
     }
   if(!BridgeJsonInt(json, "valid_for_seconds", decision.valid_for_seconds))
     {
      error_message = "Missing valid_for_seconds.";
      return false;
     }
   if(!BridgeJsonStringArray(json, "reason_codes", decision.reason_codes))
     {
      error_message = "Missing reason_codes.";
      return false;
     }
   if(!BridgeJsonRawValue(json, "confidence_info", decision.confidence_json))
      decision.confidence_json = "{}";
   return true;
  }

bool BridgeDecisionIsStale(BridgeDecision &decision)
  {
   datetime expiry = (datetime)(decision.created_at_epoch + decision.valid_for_seconds);
   return(TimeGMT() > expiry);
  }

bool BridgeActionIsOpen(string action)
  {
   return(action == "OPEN_LONG" || action == "OPEN_SHORT");
  }

bool BridgeActionIsPassive(string action)
  {
   return(action == "HOLD" || action == "BLOCK");
  }

double BridgeNormalizeVolume(string symbol, double raw_volume)
  {
   double minimum = SymbolInfoDouble(symbol, SYMBOL_VOLUME_MIN);
   double maximum = SymbolInfoDouble(symbol, SYMBOL_VOLUME_MAX);
   double step = SymbolInfoDouble(symbol, SYMBOL_VOLUME_STEP);
   if(step <= 0.0)
      return 0.0;
   double bounded = MathMax(minimum, MathMin(maximum, raw_volume));
   double steps = MathFloor(bounded / step);
   return NormalizeDouble(steps * step, 2);
  }

int BridgeResolveFillingMode(string symbol)
  {
   int filling = (int)SymbolInfoInteger(symbol, SYMBOL_FILLING_MODE);
   if((filling & SYMBOL_FILLING_IOC) == SYMBOL_FILLING_IOC)
      return ORDER_FILLING_IOC;
   if((filling & SYMBOL_FILLING_FOK) == SYMBOL_FILLING_FOK)
      return ORDER_FILLING_FOK;
   return ORDER_FILLING_RETURN;
  }

bool BridgeFreshTick(string symbol, int max_quote_age_seconds, MqlTick &tick, string &error_message)
  {
   error_message = "";
   if(!SymbolInfoTick(symbol, tick))
     {
      error_message = "Unable to load current tick.";
      return false;
     }
   if(tick.time <= 0)
     {
      error_message = "Tick timestamp is invalid.";
      return false;
     }
   if((TimeGMT() - (datetime)tick.time) > max_quote_age_seconds)
     {
      error_message = "Current quote is stale.";
      return false;
     }
   return true;
  }

bool BridgeValidateStops(string symbol, string action, MqlTick &tick, double stop_loss, double take_profit, string &error_message)
  {
   error_message = "";
   int stops_level_points = (int)SymbolInfoInteger(symbol, SYMBOL_TRADE_STOPS_LEVEL);
   double minimum_distance = stops_level_points * _Point;
   double reference_price = tick.ask;
   if(action == "OPEN_SHORT")
      reference_price = tick.bid;

   if(action == "OPEN_LONG")
     {
      if(stop_loss >= reference_price || take_profit <= reference_price)
        {
         error_message = "Long stops are on the wrong side of the market.";
         return false;
        }
      if((reference_price - stop_loss) < minimum_distance || (take_profit - reference_price) < minimum_distance)
        {
         error_message = "Long stops violate SYMBOL_TRADE_STOPS_LEVEL.";
         return false;
        }
     }
   else if(action == "OPEN_SHORT")
     {
      if(stop_loss <= reference_price || take_profit >= reference_price)
        {
         error_message = "Short stops are on the wrong side of the market.";
         return false;
        }
      if((stop_loss - reference_price) < minimum_distance || (reference_price - take_profit) < minimum_distance)
        {
         error_message = "Short stops violate SYMBOL_TRADE_STOPS_LEVEL.";
         return false;
        }
     }
   return true;
  }

double BridgeVolumeFromRiskPct(
   string symbol,
   double entry_price,
   double stop_loss,
   double risk_pct,
   double equity,
   string &error_message
)
  {
   error_message = "";
   if(risk_pct <= 0.0 || equity <= 0.0)
     {
      error_message = "risk_pct or equity is invalid.";
      return 0.0;
     }

   double tick_size = SymbolInfoDouble(symbol, SYMBOL_TRADE_TICK_SIZE);
   double tick_value = SymbolInfoDouble(symbol, SYMBOL_TRADE_TICK_VALUE);
   if(tick_size <= 0.0 || tick_value <= 0.0)
     {
      error_message = "Symbol tick metadata is unavailable.";
      return 0.0;
     }

   double stop_distance = MathAbs(entry_price - stop_loss);
   if(stop_distance <= 0.0)
     {
      error_message = "Stop distance must be positive.";
      return 0.0;
     }

   double risk_money = equity * risk_pct;
   double loss_per_lot = (stop_distance / tick_size) * tick_value;
   if(loss_per_lot <= 0.0)
     {
      error_message = "Loss per lot is invalid.";
      return 0.0;
     }

   double raw_volume = risk_money / loss_per_lot;
   double normalized = BridgeNormalizeVolume(symbol, raw_volume);
   if(normalized <= 0.0)
     {
      error_message = "Calculated volume is not tradable.";
      return 0.0;
     }
   return normalized;
  }

string BridgeJoinQuoted(string &values[])
  {
   string result = "[";
   int count = ArraySize(values);
   for(int index = 0; index < count; index++)
     {
      if(index > 0)
         result += ",";
      result += "\"" + BridgeJsonEscape(values[index]) + "\"";
     }
   result += "]";
   return result;
  }

string BridgeStatusPayload(
   string message_id,
   string symbol,
   string timeframe,
   double bid,
   double ask,
   double spread,
   BridgeBar &bars[],
   BridgePosition &positions[],
   double balance,
   double equity,
   double free_margin,
   string terminal_json
)
  {
   string bars_json = "[";
   for(int index = 0; index < ArraySize(bars); index++)
     {
      if(index > 0)
         bars_json += ",";
      bars_json += StringFormat(
         "{\"timestamp\":\"%s\",\"timestamp_epoch\":%d,\"open\":%.10f,\"high\":%.10f,\"low\":%.10f,\"close\":%.10f,\"volume\":%.2f}",
         bars[index].timestamp,
         bars[index].timestamp_epoch,
         bars[index].open,
         bars[index].high,
         bars[index].low,
         bars[index].close,
         bars[index].volume
      );
     }
   bars_json += "]";

   string positions_json = "[";
   for(int pos_index = 0; pos_index < ArraySize(positions); pos_index++)
     {
      if(pos_index > 0)
         positions_json += ",";
      string sl = "null";
      string tp = "null";
      if(positions[pos_index].has_stop_loss)
         sl = DoubleToString(positions[pos_index].stop_loss, _Digits);
      if(positions[pos_index].has_take_profit)
         tp = DoubleToString(positions[pos_index].take_profit, _Digits);
      positions_json += StringFormat(
         "{\"ticket\":%I64d,\"symbol\":\"%s\",\"direction\":\"%s\",\"volume\":%.2f,\"open_price\":%.10f,\"stop_loss\":%s,\"take_profit\":%s,\"profit\":%.2f}",
         positions[pos_index].ticket,
         BridgeJsonEscape(positions[pos_index].symbol),
         positions[pos_index].direction,
         positions[pos_index].volume,
         positions[pos_index].open_price,
         sl,
         tp,
         positions[pos_index].profit
      );
     }
   positions_json += "]";

   return StringFormat(
      "{"
      "\"schema_version\":\"1.0\","
      "\"message_type\":\"state\","
      "\"message_id\":\"%s\","
      "\"created_at\":\"%s\","
      "\"created_at_epoch\":%d,"
      "\"symbol\":\"%s\","
      "\"timeframe\":\"%s\","
      "\"timestamp\":\"%s\","
      "\"timestamp_epoch\":%d,"
      "\"bid\":%.10f,"
      "\"ask\":%.10f,"
      "\"spread\":%.2f,"
      "\"recent_bars\":%s,"
      "\"open_positions\":%s,"
      "\"balance\":%.2f,"
      "\"equity\":%.2f,"
      "\"free_margin\":%.2f,"
      "\"terminal_status\":%s"
      "}",
      message_id,
      BridgeIsoUtc(TimeGMT()),
      (int)TimeGMT(),
      BridgeJsonEscape(symbol),
      BridgeJsonEscape(timeframe),
      BridgeIsoUtc(TimeGMT()),
      (int)TimeGMT(),
      bid,
      ask,
      spread,
      bars_json,
      positions_json,
      balance,
      equity,
      free_margin,
      terminal_json
   );
  }

string BridgeExecutionPayload(
   string message_id,
   string decision_id,
   string state_message_id,
   string symbol,
   string status,
   string reason,
   string broker_order_id,
   double fill_price,
   double filled_volume,
   int retcode,
   int error_code
)
  {
   string order_id_json = "null";
   if(broker_order_id != "")
      order_id_json = "\"" + BridgeJsonEscape(broker_order_id) + "\"";

   string fill_price_json = "null";
   if(fill_price > 0.0)
      fill_price_json = DoubleToString(fill_price, _Digits);

   string fill_volume_json = "null";
   if(filled_volume > 0.0)
      fill_volume_json = DoubleToString(filled_volume, 2);

   string state_id_json = "null";
   if(state_message_id != "")
      state_id_json = "\"" + BridgeJsonEscape(state_message_id) + "\"";

   return StringFormat(
      "{"
      "\"schema_version\":\"1.0\","
      "\"message_type\":\"execution_result\","
      "\"message_id\":\"%s\","
      "\"decision_id\":\"%s\","
      "\"state_message_id\":%s,"
      "\"created_at\":\"%s\","
      "\"created_at_epoch\":%d,"
      "\"symbol\":\"%s\","
      "\"status\":\"%s\","
      "\"reason\":\"%s\","
      "\"broker_order_id\":%s,"
      "\"fill_price\":%s,"
      "\"filled_volume\":%s,"
      "\"retcode\":%d,"
      "\"error_code\":%d,"
      "\"confidence_info\":{}"
      "}",
      BridgeJsonEscape(message_id),
      BridgeJsonEscape(decision_id),
      state_id_json,
      BridgeIsoUtc(TimeGMT()),
      (int)TimeGMT(),
      BridgeJsonEscape(symbol),
      BridgeJsonEscape(status),
      BridgeJsonEscape(reason),
      order_id_json,
      fill_price_json,
      fill_volume_json,
      retcode,
      error_code
   );
  }

#endif

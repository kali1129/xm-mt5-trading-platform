#ifndef __BRIDGE_TYPES_MQH__
#define __BRIDGE_TYPES_MQH__

struct BridgeFlags
  {
   bool   allow_new_entries;
   bool   close_only;
   bool   kill_switch;
   string operator_note;
  };

string BoolText(bool value)
  {
   if(value)
      return "true";
   return "false";
  }

string TrimCopy(string value)
  {
   StringTrimLeft(value);
   StringTrimRight(value);
   return value;
  }

bool TextBool(string value)
  {
   string normalized = TrimCopy(value);
   StringToLower(normalized);
   return(normalized == "true" || normalized == "1" || normalized == "yes" || normalized == "on");
  }

#endif

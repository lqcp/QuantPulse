#pragma once
#include "common.hpp"
#ifdef HH_LIVE
namespace hh_share {
inline bool rotationService(){return std::string(CLIENT_PREFIX)=="hhR11";}
inline std::string peerRoot(){
#ifdef HH_OFFLINE_TEST
    return ROOT+"/peer";
#else
    return rotationService()?"/var/lib/half-hour-live":"/var/lib/half-hour-live/rotation";
#endif
}
inline std::string peerSymbol(){return rotationService()?LIMITED_SYMBOL:"ROTATE236";}
// The authority of the other route comes from platform permissions, never
// a strategy manifest. New programs on either route receive the same checks.
inline bool sharedInstrument(const std::string& symbol){
    return rotation::allows(symbol) && (rotationService()?symbol==LIMITED_SYMBOL:rotation::symbols().count(symbol)==1);
}
inline std::string peerPrefix(){return rotationService()?"hhL6":"hhR11";}
inline std::string sharedRoot(){
#ifdef HH_OFFLINE_TEST
    return ROOT+"/shared";
#else
    return "/var/lib/half-hour-live/shared";
#endif
}
}
#endif

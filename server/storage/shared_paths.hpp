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
inline std::string peerSymbol(){return rotationService()?"ZHIPUUSDT":"ROTATE236";}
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

#pragma once
// Fixed authorization boundaries. A worker may change decisions, never
// its venue, ledger, allowed instruments or client order identifiers.
inline constexpr char LIMITED_SYMBOL[]="ZHIPUUSDT";
#ifdef QP_SINGLE
#ifndef HH_LIVE
#error Single instrument route is live-only
#endif
inline constexpr auto& TRADE_SYMBOL=LIMITED_SYMBOL;
inline constexpr auto& STRATEGY_ID=TRADE_SYMBOL;
inline constexpr char SLOT[]="zhipu";
inline constexpr char CLIENT_PREFIX[]="hhL6";
inline constexpr char RUN_NAME[]="live/baseline/ZHIPUUSDT";
inline constexpr char FUNDS_SYMBOL[]="ZHIPUUSDT";
inline constexpr char BUILD[]="native-v6-live";
inline std::string ROOT="/var/lib/half-hour-live";
inline std::string MARKET_ROOT="/var/lib/half-hour-market";
#else
inline constexpr char SLOT[]="rotation";
inline constexpr char STRATEGY_ID[]="ROTATE236";
inline constexpr char FUNDS_SYMBOL[]="";
#ifdef HH_LIVE
inline std::string ROOT="/var/lib/half-hour-live/rotation";
inline std::string MARKET_ROOT="/var/lib/half-hour-market/rotation";
inline constexpr char CLIENT_PREFIX[]="hhR11";
inline constexpr char RUN_NAME[]="live/baseline/ROTATE236";
inline constexpr char BUILD[]="native-v11-rotation";
#else
inline std::string ROOT="/var/lib/half-hour-demo";
inline std::string& MARKET_ROOT=ROOT;
inline constexpr char CLIENT_PREFIX[]="hhB1";
inline constexpr char RUN_NAME[]="paper/baseline/demo-v1";
inline constexpr char BUILD[]="native-v3";
#endif
#endif
#ifdef HH_LIVE
inline constexpr char SUCCESS[]="LIVE_OK";
inline constexpr char VENUE[]="live";
#else
inline constexpr char SUCCESS[]="PAPER_OK";
inline constexpr char VENUE[]="demo";
#endif
// This table is compiled into the executable. A different runtime universe
// cannot expand the set of allowed symbols or move one to a different calendar.
namespace rotation {
inline const std::map<std::string,std::string>& symbols(){
    static const std::map<std::string,std::string> allowed={
        {"AAOIUSDT","US"},
        {"AAPLUSDT","US"},
        {"ABBVUSDT","US"},
        {"ACNUSDT","US"},
        {"ADBEUSDT","US"},
        {"AGPUUSDT","US"},
        {"AKAMUSDT","US"},
        {"ALABUSDT","US"},
        {"AMATUSDT","US"},
        {"AMCUSDT","US"},
        {"AMDLUSDT","US"},
        {"AMDUSDT","US"},
        {"AMGNUSDT","US"},
        {"AMZNUSDT","US"},
        {"ANDDUSDT","US"},
        {"ANETUSDT","US"},
        {"ANTUSDT","US"},
        {"ANUUUSDT","US"},
        {"APLDUSDT","US"},
        {"APPUSDT","US"},
        {"ARMUSDT","US"},
        {"ARTYUSDT","US"},
        {"ASMLUSDT","US"},
        {"ASTSUSDT","US"},
        {"AVGOUSDT","US"},
        {"AXTIUSDT","US"},
        {"BABAUSDT","US"},
        {"BACUSDT","US"},
        {"BBXUSDT","US"},
        {"BEUSDT","US"},
        {"BITOUSDT","US"},
        {"BMNRUSDT","US"},
        {"BNCUSDT","US"},
        {"BOTUSDT","US"},
        {"BRKBUSDT","US"},
        {"BSPUSDT","US"},
        {"BWETUSDT","US"},
        {"BXUSDT","US"},
        {"BYDUSDT","HK"},
        {"CATUSDT","US"},
        {"CBRSUSDT","US"},
        {"CCJUSDT","US"},
        {"CEGUSDT","US"},
        {"CIENUSDT","US"},
        {"COHRUSDT","US"},
        {"COINUSDT","US"},
        {"COSTUSDT","US"},
        {"CRCLUSDT","US"},
        {"CRDOUSDT","US"},
        {"CRMLUSDT","US"},
        {"CRMUSDT","US"},
        {"CRWDUSDT","US"},
        {"CRWVUSDT","US"},
        {"CSCOUSDT","US"},
        {"CSOPSAMSUNG2LUSDT","KR"},
        {"CSOPSKHYNIX2LUSDT","KR"},
        {"CVNAUSDT","US"},
        {"CXMTUSDT","CN"},
        {"CYPHUSDT","US"},
        {"DAMDUSDT","US"},
        {"DDOGUSDT","US"},
        {"DELLUSDT","US"},
        {"DISUSDT","US"},
        {"DJTUSDT","US"},
        {"DKNGUSDT","US"},
        {"DRAMUSDT","US"},
        {"EBAYUSDT","US"},
        {"EQTUSDT","US"},
        {"ETNUSDT","US"},
        {"EWYUSDT","KR"},
        {"EWZSUSDT","US"},
        {"EWZUSDT","US"},
        {"FLEXUSDT","US"},
        {"FLNCUSDT","US"},
        {"FRHCUSDT","US"},
        {"FTNTUSDT","US"},
        {"FWDIUSDT","US"},
        {"GDXUSDT","US"},
        {"GEVUSDT","US"},
        {"GIGADEVUSDT","HK"},
        {"GLWUSDT","US"},
        {"GMEUSDT","US"},
        {"GOOGLUSDT","US"},
        {"GPROUSDT","US"},
        {"GSUSDT","US"},
        {"GTLBUSDT","US"},
        {"HANMIUSDT","KR"},
        {"HDUSDT","US"},
        {"HIMSUSDT","US"},
        {"HK0625USDT","HK"},
        {"HK0700USDT","HK"},
        {"HK0992USDT","HK"},
        {"HK1810USDT","HK"},
        {"HK1888USDT","HK"},
        {"HOODUSDT","US"},
        {"HPEUSDT","US"},
        {"HUTUSDT","US"},
        {"HYUNDAIUSDT","KR"},
        {"IBITUSDT","US"},
        {"IBKRUSDT","US"},
        {"IBMUSDT","US"},
        {"IGVUSDT","US"},
        {"INTCUSDT","US"},
        {"INTWUSDT","US"},
        {"IONQUSDT","US"},
        {"IRENUSDT","US"},
        {"IVVUSDT","US"},
        {"IWMUSDT","US"},
        {"JDUSDT","HK"},
        {"JNJUSDT","US"},
        {"JPMUSDT","US"},
        {"KLACUSDT","US"},
        {"KODEX200USDT","KR"},
        {"KORUUSDT","KR"},
        {"KOUSDT","US"},
        {"KSTRUSDT","CN"},
        {"KUAISHOUUSDT","HK"},
        {"LGELECTRONICSUSDT","KR"},
        {"LITEUSDT","US"},
        {"LLYUSDT","US"},
        {"LRCXUSDT","US"},
        {"LYTEUSDT","US"},
        {"MARAUSDT","US"},
        {"MCDUSDT","US"},
        {"MDBUSDT","US"},
        {"MDTUSDT","US"},
        {"MEITUANUSDT","HK"},
        {"MELIUSDT","US"},
        {"METAUSDT","US"},
        {"MINIMAXUSDT","HK"},
        {"MPUSDT","US"},
        {"MRKUSDT","US"},
        {"MRNAUSDT","US"},
        {"MRVLUSDT","US"},
        {"MSFTUSDT","US"},
        {"MSTRUSDT","US"},
        {"MSTUUSDT","US"},
        {"MUUSDT","US"},
        {"MUUUSDT","US"},
        {"MVLLUSDT","US"},
        {"NAVERUSDT","KR"},
        {"NBISUSDT","US"},
        {"NETUSDT","US"},
        {"NFLXUSDT","US"},
        {"NIOUSDT","US"},
        {"NKEUSDT","US"},
        {"NOKUSDT","US"},
        {"NOWUSDT","US"},
        {"NUUSDT","US"},
        {"NVDAUSDT","US"},
        {"NVDLUSDT","US"},
        {"NVDUSDT","US"},
        {"NVOUSDT","US"},
        {"OKLOUSDT","US"},
        {"ONDSUSDT","US"},
        {"ORCLUSDT","US"},
        {"OXYUSDT","US"},
        {"PANWUSDT","US"},
        {"PATHUSDT","US"},
        {"PAYPUSDT","US"},
        {"PDDUSDT","US"},
        {"PENGUSDT","US"},
        {"PFEUSDT","US"},
        {"PLTRUSDT","US"},
        {"POPMARTUSDT","HK"},
        {"PYPLUSDT","US"},
        {"QCOMUSDT","US"},
        {"QNTXUSDT","US"},
        {"QQQUSDT","US"},
        {"RAMUSDT","US"},
        {"RBLXUSDT","US"},
        {"RDDTUSDT","US"},
        {"RDWUSDT","US"},
        {"RIVNUSDT","US"},
        {"RKLBUSDT","US"},
        {"RUMUSDT","US"},
        {"SAMSUNGEMUSDT","KR"},
        {"SAMSUNGUSDT","KR"},
        {"SECZUSDT","US"},
        {"SHAZUSDT","US"},
        {"SHOPUSDT","US"},
        {"SKDDUSDT","KR"},
        {"SKHYNIXUSDT","KR"},
        {"SKHYUSDT","KR"},
        {"SKUUUSDT","KR"},
        {"SMCIUSDT","US"},
        {"SMHUSDT","US"},
        {"SMRUSDT","US"},
        {"SNDKUSDT","US"},
        {"SNOWUSDT","US"},
        {"SNPSUSDT","US"},
        {"SNXXUSDT","US"},
        {"SOFIUSDT","US"},
        {"SOXLUSDT","US"},
        {"SOXSUSDT","US"},
        {"SOXXUSDT","US"},
        {"SPCXUSDT","US"},
        {"SPYUSDT","US"},
        {"SQQQUSDT","US"},
        {"STMUSDT","US"},
        {"STRCUSDT","US"},
        {"STXXUSDT","US"},
        {"TBTUSDT","US"},
        {"TEAMUSDT","US"},
        {"TEMUSDT","US"},
        {"TERUSDT","US"},
        {"TMFUSDT","US"},
        {"TQQQUSDT","US"},
        {"TSLAUSDT","US"},
        {"TSLLUSDT","US"},
        {"TTWOUSDT","US"},
        {"TWSTUSDT","US"},
        {"TXNUSDT","US"},
        {"TZAUSDT","US"},
        {"UBERUSDT","US"},
        {"UNHUSDT","US"},
        {"UNITREEUSDT","CN"},
        {"URNMUSDT","US"},
        {"USARUSDT","US"},
        {"USDEXUSDT","US"},
        {"UVXYUSDT","US"},
        {"VKTXUSDT","US"},
        {"VRTUSDT","US"},
        {"VSTUSDT","US"},
        {"VUSDT","US"},
        {"WDCUSDT","US"},
        {"WENUSDT","US"},
        {"WMTUSDT","US"},
        {"XBIUSDT","US"},
        {"XLEUSDT","US"},
        {"XOMUSDT","US"},
        {"ZCSHUSDT","US"},
        {"ZHIPUUSDT","HK"},
        {"ZHONGJIUSDT","HK"},
        {"ZMUSDT","US"},
        {"ZSUSDT","US"},
    };
    return allowed;
}
inline bool allows(const std::string& name){
#ifdef QP_SINGLE
    return name==TRADE_SYMBOL;
#else
    return symbols().count(name)==1;
#endif
}
inline const std::string& market(const std::string& name){return symbols().at(name);}
}

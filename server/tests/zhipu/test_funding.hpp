#pragma once
#if defined(HH_OFFLINE_TEST) && defined(HH_LIVE)
inline void sharedSettlementChecks(){
    using hh_funds::units;
    auto newSettlement=[](){return hh_funds::Settlement(TRADE_SYMBOL);};
    auto fill=[](int order,int tid,int time,int leg,int dir,const std::string& size,
                 const std::string& price,const std::string& quote){
        return J::object({{"symbol","ZHIPUUSDT"},{"orderId",order},{"id",tid},{"time",time},
                 {"positionSide",hh_funds::hedgeLeg(leg)},{"side",dir==1?"BUY":"SELL"},
                 {"qty",size},{"price",price},{"quoteQty",quote},{"commission","0.00000001"},
                 {"commissionAsset","USDT"},{"realizedPnl","-999"}});
    };
    struct FundingStub {
        J rates,history;
        J get(const std::string& path,const ::Params& request) {
            check(request.at("symbol")=="ZHIPUUSDT","funding symbol");
            if(path=="/fapi/v1/fundingRate")return rates;
            check(path=="/fapi/v1/income"&&request.at("incomeType")=="FUNDING_FEE","funding endpoint");
            return history;
        }
    };
    for(int side:{1,-1}){
        Scene s;
        auto settlement=newSettlement();
        auto a=fill(1,1,100000,side,side,"0.25","99","24.75");
        auto b=fill(1,2,100020,side,side,"0.75","101","75.75");
        auto c=fill(2,3,170000,side,-side,"0.5","103","51.5");
        auto d=fill(3,4,180000,side,-side,"0.5","105","52.5");
        settlement.order(J::array({a,b}),1,1,side,true);
        settlement.order(J::array({c}),2,.5L,-side,false);
        FundingStub api;
        refused([&]{settlement.funding(api,150000,side);},"partial close");
        settlement.order(J::array({d}),3,.5L,-side,false);
        check(settlement.gross==side*units("3.5")&&settlement.entryQuote==units("100.5")&&
              settlement.exitQuote==units("104")&&settlement.entryFees==2&&settlement.exitFees==2&&
              settlement.fees==4,"own fill quotes replace merged realized PnL");
        refused([&]{auto wrong=a;wrong["quoteQty"]="25";newSettlement().order(J::array({wrong}),1,.25L,side,true);},"bad consideration");
        refused([&]{auto wrong=a;wrong.erase("quoteQty");newSettlement().order(J::array({wrong}),1,.25L,side,true);},"missing consideration");
        refused([&]{auto wrong=a;wrong["commissionAsset"]="OTHER";newSettlement().order(J::array({wrong}),1,.25L,side,true);},"unknown fee currency");
        auto mixed=newSettlement();
        auto charged=a,partial=c;
        charged["commissionAsset"]="BNB";charged["commission"]="0.00001234";
        partial["commissionAsset"]="BNB";partial["commission"]="0.00005678";
        mixed.order(J::array({charged,b}),1,1,side,true);
        mixed.order(J::array({partial}),2,.5L,-side,false);
        mixed.order(J::array({d}),3,.5L,-side,false);
        check(mixed.entryFees==1&&mixed.exitFees==1&&mixed.fees==2&&
              mixed.entryFeesBNB==1234&&mixed.exitFeesBNB==5678&&mixed.gross==settlement.gross,
              "split USDT/BNB trades and partial exits stay in their own assets");
        refused([&]{auto row=charged; row["commission"]="0.000000001";
                    newSettlement().order(J::array({row}),1,.25L,side,true);},"BNB precision");
        refused([&]{newSettlement().order(J::array({a,a}),1,.5L,side,true);},"duplicate fill");
        auto write=[&](J row,long double volume){
            Book other(hh_share::peerRoot()+"/ledger.db");
            other.fills(J::array({row}),"ZHIPUUSDT",row["orderId"].i(),volume);
        };
        write(fill(4,5,120000,side,side,"2","99","198"),2);
        auto event=J::object({{"symbol","ZHIPUUSDT"},{"fundingTime",150000},{"markPrice","100"},{"fundingRate","0.001"}});
        auto income=J::object({{"symbol","ZHIPUUSDT"},{"time",150002},{"incomeType","FUNDING_FEE"},
                        {"asset","USDT"},{"income",side==1?"-0.3":"0.3"},{"tranId",111}});
        api.rates=J::array({event});api.history=J::array({income});
        auto amount=[&](){return settlement.funding(api,150000,side);};
        check(amount()==-side*units("0.1"),"funding share");
        // At the next event the first partial exit has left 0.5 units of
        // our original unit open. The peer still holds its full 2 units.
        auto late=event;late["fundingTime"]=175000;
        auto part=income;part["time"]=175001;part["tranId"]=333;
        part["income"]=side==1?"-0.25":"0.25";
        api.rates.push_back(late);api.history.push_back(part);
        check(amount()==-side*units("0.15"),"split after partial close");
        api.rates=J::array({event});api.history=J::array({income});
        api.rates[0].erase("markPrice");
        refused(amount,"unverified combined volume");
        api.rates=J::array({event});
        api.history[0]["income"]=side==1?"-0.29":"0.29";
        refused(amount,"incorrect combined funding");
        write(fill(5,6,140000,side,-side,"2","100","200"),2);
        write(fill(6,7,141000,-side,-side,"2","100","200"),2);
        income["income"]=side==1?"-0.1":"0.1";
        auto peerIncome=income;
        peerIncome["tranId"]=222;peerIncome["income"]=side==1?"0.2":"-0.2";
        api.history=J::array({income});
        refused(amount,"missing opposing payment");
        api.history=J::array({peerIncome,income});
        check(amount()==-side*units("0.1"),"opposite payment isolated");
        event["fundingRate"]="-0.001";api.rates=J::array({event});
        refused(amount,"incorrect sign for venue size");
        income["income"]=side==1?"0.1":"-0.1";
        peerIncome["income"]=side==1?"-0.2":"0.2";
        api.history=J::array({peerIncome,income});
        check(amount()==side*units("0.1"),"negative rate");
        peerIncome["tranId"]=111;api.history=J::array({peerIncome,income});
        refused(amount,"repeated income id");
        peerIncome["tranId"]=222;api.history=J::array({peerIncome,income});
        write(fill(7,8,150000,-side,side,"2","100","200"),2);
        refused(amount,"execution simultaneous with funding");
        std::filesystem::remove(hh_share::peerRoot()+"/ledger.db");
        refused(amount,"missing peer ledger");
    }
    for(int mode:{1,2,3}){
        Scene h; h.start();
        h.api.payBNB=bool(mode&1);
        h.enter(mode==2?-1:1);
        const auto position=h.book.state["pos"];
        check((position["entryFee"].num()==0)==h.api.payBNB &&
              units(position["entryFeeBNB"].str())==(h.api.payBNB?1900:0),
              "entry commission asset");
        h.engine.fee(); // replay a saved entry, no additional debit
        h.api.payBNB=bool(mode&2);
        h.engine.close("FLAT");
        const auto& t=h.book.state["last_trade"];
        check(!h.engine.pending()&&!h.engine.hasPosition()&&h.api.orders==2,"normal close");
        check(units(t["entryFeeBNB"].str())==((mode&1)?1900:0) &&
              units(t["exitFeeBNB"].str())==((mode&2)?2100:0) &&
              (t["exitFee"].num()==0)==h.api.payBNB, "asset-specific exit receipt");
        const auto credited=units(t["gross"].str())-units(t["entryFee"].str())-
            units(t["exitFee"].str())+units(t["funding"].str());
        check(credited==units(t["net"].str()) && credited==units(h.book.state["allocationPnl"].str()) &&
              hh::near(h.api.wallet-10000,credited/100000000.L), "matched cash debits only");
        Book reopened(ROOT+"/ledger.db");
        const auto rows=reopened.cashFills(t["symbol"].str(),t["oid"].i());
        check(rows.size()==1&&rows[0]["commissionAsset"].str()==((mode&1)?"BNB":"USDT")&&
              units(reopened.state["last_trade"]["entryFeeBNB"].str())==((mode&1)?1900:0),
              "commission asset survives restart");
    }
    using hh_funds::Settlement;
    for(auto income:{101,-101}){
        const auto share=Settlement::portion(income,hh_share::rotationService()?2:1,hh_share::rotationService()?1:2);
        check(share==(hh_share::rotationService()?income-income/3:income/3),"conserved rounding");
    }
    std::cout<<"PASS exact local quotes, merged leg funding, split rounding, opposite payments and refusal cases\n";
}
#endif

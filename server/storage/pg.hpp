#pragma once
#include "common.hpp"
#if __has_include(<libpq-fe.h>)
#include <libpq-fe.h>
#elif __has_include(<postgresql/libpq-fe.h>)
#include <postgresql/libpq-fe.h>
#else
// Minimal declarations for clients where only the shared library is installed.
extern "C" {
struct pg_conn; using PGconn=pg_conn; struct pg_result; using PGresult=pg_result;
PGconn* PQconnectdbParams(const char*const*,const char*const*,int);
int PQstatus(const PGconn*);
void PQfinish(PGconn*);
void PQclear(PGresult*);
int PQntuples(const PGresult*);
int PQnfields(const PGresult*);
int PQresultStatus(const PGresult*);
char* PQresultErrorField(const PGresult*,int);
char* PQcmdStatus(PGresult*);
int PQgetisnull(const PGresult*,int,int);
int PQgetlength(const PGresult*,int,int);
char* PQgetvalue(const PGresult*,int,int);
PGresult* PQexecParams(PGconn*,const char*,int,const unsigned int*,const char*const*,const int*,const int*,int);
}
#define CONNECTION_OK 0
#define PGRES_COMMAND_OK 1
#define PGRES_TUPLES_OK 2
#define PG_DIAG_SQLSTATE 'C'
#endif
namespace pg {
using std::string;
inline string schema(){
#if defined(QP_SINGLE)
    return "qp_zhipu";
#elif defined(HH_LIVE)
    return "qp_rotation";
#else
    return "qp_demo";
#endif
}
inline string owner(){return schema();}
inline string peer(){return schema()=="qp_rotation"?"qp_zhipu":"qp_rotation";}

class Rows {
    std::unique_ptr<PGresult,decltype(&PQclear)> ptr;
    void valid(int r,int c)const{
        check(r>=0&&r<size()&&c>=0&&c<PQnfields(ptr.get()),"PG_BOUNDS");
    }
public:
    explicit Rows(PGresult* p):ptr(p,&PQclear){}
    int size()const{return PQntuples(ptr.get());}
    bool null(int r,int c)const{valid(r,c);return PQgetisnull(ptr.get(),r,c);}
    string text(int r,int c)const{
        check(!null(r,c),"PG_NULL");
        return string(PQgetvalue(ptr.get(),r,c),PQgetlength(ptr.get(),r,c));
    }
    long long integer(int r,int c)const{
        auto s=text(r,c);size_t pos=0;long long v=std::stoll(s,&pos);
        check(pos==s.size(),"PG_INTEGER");return v;
    }
    uint64_t bits(int r,int c)const{
        check(!null(r,c)&&PQgetlength(ptr.get(),r,c)==8,"PG_BINARY");
        uint64_t v;std::memcpy(&v,PQgetvalue(ptr.get(),r,c),8);
#if __BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__
        return __builtin_bswap64(v);
#else
        return v;
#endif
    }
};
class Db {
    std::unique_ptr<PGconn,decltype(&PQfinish)> handle{nullptr,&PQfinish};
public:
    explicit Db(const string& user){
        const char* keys[]={"host","port","user","dbname","application_name","connect_timeout","sslmode","gssencmode",nullptr};
        const char* vals[]={"/run/quantpulse-pg","5432",user.c_str(),"quantpulse","quantpulse6","3","disable","disable",nullptr};
        handle.reset(PQconnectdbParams(keys,vals,0));
        check(handle && PQstatus(handle.get())==CONNECTION_OK,"PG_CONNECT");
    }
    bool good()const{return handle&&PQstatus(handle.get())==CONNECTION_OK;}
    Rows query(const string& sql,const std::vector<string>& params={},int binary=0){
        check(good(),"PG_DISCONNECTED");
        std::vector<const char*> v;v.reserve(params.size());
        for(auto& p:params){check(p.find(char(0))==string::npos,"PG_EMBEDDED_NUL");v.push_back(p.c_str());}
        PGresult* result=PQexecParams(handle.get(),sql.c_str(),int(v.size()),nullptr,v.data(),nullptr,nullptr,binary);
        check(result,"PG_NO_RESPONSE");
        Rows out(result);
        auto status=PQresultStatus(result);
        if(status!=PGRES_COMMAND_OK&&status!=PGRES_TUPLES_OK){
            const char* code=PQresultErrorField(result,PG_DIAG_SQLSTATE);
            throw std::runtime_error("PG_QUERY_"+string(code?code:"UNKNOWN"));
        }
        if(sql=="COMMIT")check(string(PQcmdStatus(result))=="COMMIT","PG_COMMIT_FAILED");
        return out;
    }
    void exec(const string& sql,const std::vector<string>& params={}){(void)query(sql,params);}
};
}

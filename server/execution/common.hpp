#pragma once
#include <bits/stdc++.h>
#include "sql.h"
#if __has_include(<json-c/json.h>)
#include <json-c/json.h>
#include <json-c/json_object_iterator.h>
#else
extern "C" {
struct json_object;struct json_tokener;
struct json_object_iterator {const void *opaque_;};
json_tokener* json_tokener_new();void json_tokener_free(json_tokener*);
void json_tokener_set_flags(json_tokener*,int);
json_object* json_tokener_parse_ex(json_tokener*,const char*,int);int json_tokener_get_error(json_tokener*);
int json_object_put(json_object*);
int json_object_get_type(const json_object*);int json_object_get_boolean(const json_object*);
int64_t json_object_get_int64(const json_object*);double json_object_get_double(const json_object*);
const char* json_object_get_string(json_object*);int json_object_get_string_len(const json_object*);
size_t json_object_array_length(const json_object*);json_object* json_object_array_get_idx(const json_object*,size_t);
json_object_iterator json_object_iter_begin(json_object*);json_object_iterator json_object_iter_end(const json_object*);
int json_object_iter_equal(const json_object_iterator*,const json_object_iterator*);
const char* json_object_iter_peek_name(const json_object_iterator*);
json_object* json_object_iter_peek_value(const json_object_iterator*);
void json_object_iter_next(json_object_iterator*);
}
#endif
using Params=std::map<std::string,std::string>;
#if defined(HH_LIVE) && !defined(HH_CONTROL)
#error Live never builds without per-run control
#endif
#include "permissions.hpp"
constexpr long long BAR=1800,DAY=86400;
inline long long now_ms(){return std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::system_clock::now().time_since_epoch()).count();}
inline long long now_s(){return now_ms()/1000;}
inline double mono_ms(){return std::chrono::duration<double,std::milli>(std::chrono::steady_clock::now().time_since_epoch()).count();}
inline void check(bool ok,const std::string &msg){if(!ok)throw std::runtime_error(msg);}
inline std::string fmt(long double n){
 check(std::isfinite(n),"non-finite");
 std::ostringstream s;s<<std::fixed<<std::setprecision(14)<<n;auto v=s.str();
 while(v.back()=='0')v.pop_back();
 if(v.back()=='.')v.pop_back();
 return v=="-0"?"0":v;
}
struct J{
 using A=std::vector<J>;using O=std::map<std::string,J>;
 std::variant<std::nullptr_t,bool,long long,long double,std::string,A,O> v=nullptr;
 J()=default; J(std::nullptr_t){} J(bool b):v(b){}
 template<typename N,std::enable_if_t<std::is_integral<N>::value,int> =0> J(N n):v((long long)n){}
 J(double n):v((long double)n){} J(long double n):v(n){}
 J(const std::string&s):v(s){} J(std::string&&s):v(std::move(s)){}
 J(const char*s):v(std::string(s)){}
 static J array(A a={}){J j;j.v=std::move(a);return j;}
 static J object(O o={}){J j;j.v=std::move(o);return j;}
 bool is_null()const{return v.index()==0;}
 bool is_bool()const{return v.index()==1;}
 bool is_integer()const{return v.index()==2;}
 bool is_number()const{return is_integer()||v.index()==3;}
 bool is_string()const{return v.index()==4;}
 bool is_array()const{return v.index()==5;}
 bool is_object()const{return v.index()==6;}
 A& arr(){return std::get<A>(v);}const A& arr()const{return std::get<A>(v);}
 O& obj(){return std::get<O>(v);}const O& obj()const{return std::get<O>(v);}
 J& operator[](const std::string&key){if(is_null())v=O{};return obj()[key];}
 const J& operator[](const std::string&key)const{static const J nil;if(is_null())return nil;
 auto it=obj().find(key);return it==obj().end()?nil:it->second;}
 J& operator[](size_t i){return arr().at(i);}const J& operator[](size_t i)const{return arr().at(i);}
 bool contains(const std::string&key)const{return is_object()&&obj().count(key);}
 void erase(const std::string&key){if(is_object())obj().erase(key);}
 void push_back(J value){arr().push_back(std::move(value));}
 size_t size()const{return is_array()?arr().size():is_object()?obj().size():is_string()?std::get<4>(v).size():0;}
 std::string str()const{if(is_integer())return std::to_string(std::get<2>(v));if(is_number())return fmt(std::get<3>(v));
 return std::get<4>(v);}
 std::string str(const std::string&d)const{return is_null()?d:str();}
 long double num()const{
 if(is_integer())return std::get<2>(v);
 if(is_number()){auto n=std::get<3>(v);check(std::isfinite(n),"bad number");return n;}
 const auto&s=std::get<4>(v);size_t used=0;auto n=std::stold(s,&used);
 check(used==s.size()&&std::isfinite(n),"bad decimal");return n;}
 long double num(long double d)const{return is_null()?d:num();}
 long long i()const{if(is_integer())return std::get<2>(v);auto n=num();
 check(n>=LLONG_MIN&&n<=LLONG_MAX&&truncl(n)==n,"bad integer");return (long long)n;}
 long long i(long long d)const{return is_null()?d:i();}
 bool flag()const{return std::get<1>(v);}bool flag(bool d)const{return is_null()?d:flag();}
 static J convert(json_object* p){
 if(!p)return J();
 switch((int)json_object_get_type(p)){
 case 0:return J();
 case 1:return bool(json_object_get_boolean(p));
 case 2:return json_object_get_double(p);
 case 3:return (long long)json_object_get_int64(p);
 case 4:{auto j=object();auto it=json_object_iter_begin(p),end=json_object_iter_end(p);
 for(;!json_object_iter_equal(&it,&end);json_object_iter_next(&it))
 j.obj().emplace(json_object_iter_peek_name(&it),convert(json_object_iter_peek_value(&it)));
 return j;}
 case 5:{auto j=array();auto n=json_object_array_length(p);j.arr().reserve(n);
 for(size_t i=0;i<n;++i)j.push_back(convert(json_object_array_get_idx(p,i)));return j;}
 case 6:return std::string(json_object_get_string(p),json_object_get_string_len(p));
 default:throw std::runtime_error("bad JSON type");
 }}
 static J parse(const std::string&s){
 check(s.size()<32*1024*1024&&s.find(char(0))==s.npos,"bad json length");
 std::unique_ptr<json_tokener,decltype(&json_tokener_free)> tok(json_tokener_new(),json_tokener_free);
 check(bool(tok),"json alloc");json_tokener_set_flags(tok.get(),1);
 std::unique_ptr<json_object,decltype(&json_object_put)> p(json_tokener_parse_ex(tok.get(),s.c_str(),(int)s.size()+1),json_object_put);
 check((int)json_tokener_get_error(tok.get())==0,"JSON parse failed");
 return convert(p.get());}
 static std::string quote(const std::string&s){
 std::string out(1,34);
 static const char* hex="0123456789abcdef";
 for(unsigned char c:s){if(c==34||c==92)out+=char(92);
 if(c<32){out+=char(92);out+="u00";out+=hex[c>>4];out+=hex[c&15];}
 else out+=char(c);}out+=char(34);return out;}
 std::string dump()const{
 if(is_null())return "null";if(is_bool())return flag()?"true":"false";
 if(is_integer())return str();if(is_number()){std::ostringstream os;os<<std::setprecision(18)<<num();return os.str();}
 if(is_string())return quote(std::get<4>(v));
 std::string r=is_array()?"[":"{";bool comma=false;
 if(is_array()){for(auto &x:arr()){if(comma)r+=",";comma=true;r+=x.dump();}return r+"]";}
 for(auto &x:obj()){if(comma)r+=",";comma=true;r+=quote(x.first)+":"+x.second.dump();}return r+"}";}
};
inline J readjson(std::string path){std::ifstream in(path);check(bool(in),"config unavailable");
 return J::parse(std::string(std::istreambuf_iterator<char>(in),{}));}

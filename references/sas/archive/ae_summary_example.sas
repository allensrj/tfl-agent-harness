/* Table 14.3.1.2 - Treatment-Emergent Adverse Events by SOC and PT - Safety Population */
libname inlib '/work/input_file/Dataset';

/* ---------- denominators from ADSL (SAFFL = Y) by TRT01A ---------- */
data work.adsl_s;
  set inlib.adsl;
  where SAFFL='Y';
  length GRPC $1;
  if TRT01A='Placebo' then GRPC='P';
  else if TRT01A='Xanomeline Low Dose' then GRPC='L';
  else if TRT01A='Xanomeline High Dose' then GRPC='H';
  keep USUBJID GRPC;
run;

proc sort data=work.adsl_s out=work.adsl_u nodupkey;
  by GRPC USUBJID;
run;

proc freq data=work.adsl_u noprint;
  tables GRPC / out=work.den_g;
run;

data work.den_g;
  set work.den_g(keep=GRPC COUNT);
  rename COUNT=N;
run;

proc sort data=work.den_g;
  by GRPC;
run;

proc transpose data=work.den_g out=work.den_t(keep=P L H);
  id GRPC;
  var N;
run;

data work.den_t;
  set work.den_t;
  KEY=1;
run;

proc sort data=work.adsl_s out=work.adsl_a nodupkey;
  by USUBJID;
run;

data work.adsl_a;
  set work.adsl_a(keep=USUBJID);
  ONE=1;
run;

proc means data=work.adsl_a nway noprint;
  var ONE;
  output out=work.den_ov(drop=_TYPE_ _FREQ_) n=NALL;
run;

data work.den_ov;
  set work.den_ov;
  KEY=1;
run;

proc sort data=work.den_t;
  by KEY;
run;

proc sort data=work.den_ov;
  by KEY;
run;

data work.den1;
  merge work.den_t(rename=(P=NPL L=NLOW H=NHIGH))
        work.den_ov(keep=KEY NALL);
  by KEY;
  keep KEY NPL NLOW NHIGH NALL;
run;

/* ---------- numerators from ADAE (SAFFL = Y and TRTEMFL = Y) ---------- */
data work.ae_te;
  set inlib.adae;
  where SAFFL='Y' and TRTEMFL='Y';
  length GRPC $1;
  if TRTA='Placebo' then GRPC='P';
  else if TRTA='Xanomeline Low Dose' then GRPC='L';
  else if TRTA='Xanomeline High Dose' then GRPC='H';
  keep USUBJID GRPC AEBODSYS AEDECOD AOCCFL AOCCSFL AOCCPFL;
run;

data work.lv1;
  length SOC PT $200;
  set work.ae_te(where=(AOCCFL='Y'));
  LVL=1;
  SOC='';
  PT='';
  keep LVL SOC PT USUBJID GRPC;
run;

data work.lv2;
  length SOC PT $200;
  set work.ae_te(where=(AOCCSFL='Y'));
  LVL=2;
  SOC=AEBODSYS;
  PT='';
  keep LVL SOC PT USUBJID GRPC;
run;

data work.lv3;
  length SOC PT $200;
  set work.ae_te(where=(AOCCPFL='Y'));
  LVL=3;
  SOC=AEBODSYS;
  PT=AEDECOD;
  keep LVL SOC PT USUBJID GRPC;
run;

data work.rec;
  set work.lv1 work.lv2 work.lv3;
  ONE=1;
run;

proc sort data=work.rec out=work.rec_g nodupkey;
  by LVL SOC PT GRPC USUBJID;
run;

proc summary data=work.rec_g nway missing;
  class LVL SOC PT GRPC;
  var ONE;
  output out=work.cnt_g(drop=_TYPE_ _FREQ_) n=N;
run;

proc sort data=work.rec out=work.rec_a nodupkey;
  by LVL SOC PT USUBJID;
run;

proc summary data=work.rec_a nway missing;
  class LVL SOC PT;
  var ONE;
  output out=work.cnt_a(drop=_TYPE_ _FREQ_) n=N;
run;

data work.cnt_a;
  length GRPC $1;
  set work.cnt_a;
  GRPC='A';
run;

data work.cnt_all;
  set work.cnt_g work.cnt_a;
run;

proc sort data=work.cnt_all;
  by LVL SOC PT;
run;

proc transpose data=work.cnt_all out=work.wide(drop=_NAME_ _LABEL_);
  by LVL SOC PT;
  id GRPC;
  var N;
run;

/* ---------- row ordering: descending Overall count, then alphabetical ---------- */
data work.socord;
  set work.wide(where=(LVL=2));
  NA=A;
  keep SOC NA;
run;

proc sort data=work.socord;
  by descending NA SOC;
run;

data work.socord;
  set work.socord;
  SOCORD=_N_;
  keep SOC SOCORD;
run;

data work.ptord;
  set work.wide(where=(LVL=3));
  NA=A;
  keep SOC PT NA;
run;

proc sort data=work.ptord;
  by SOC descending NA PT;
run;

data work.ptord;
  set work.ptord;
  by SOC;
  if first.SOC then PTORD=0;
  PTORD+1;
  keep SOC PT PTORD;
run;

proc sort data=work.ptord;
  by SOC PT;
run;

proc sort data=work.socord;
  by SOC;
run;

data work.ptord;
  merge work.ptord work.socord;
  by SOC;
  keep SOC PT PTORD SOCORD;
run;

/* ---------- row framework ---------- */
data work.r_lead;
  length ROW $200;
  SOCORD=0;
  TORD=0;
  PTORD=0;
  BLANK=1;
  P=.;
  L=.;
  H=.;
  A=.;
  output;
  keep SOCORD TORD PTORD BLANK ROW P L H A;
run;

data work.r_any;
  length ROW $200;
  set work.wide(where=(LVL=1));
  SOCORD=0;
  TORD=1;
  PTORD=0;
  BLANK=0;
  ROW='At Least One TEAE';
  keep SOCORD TORD PTORD BLANK ROW P L H A;
run;

data work.r_blank;
  length ROW $200;
  set work.socord(keep=SOCORD);
  TORD=0;
  PTORD=0;
  BLANK=1;
  ROW='';
  P=.;
  L=.;
  H=.;
  A=.;
  keep SOCORD TORD PTORD BLANK ROW P L H A;
run;

proc sort data=work.wide(where=(LVL=2)) out=work.tmp_soc(keep=SOC P L H A);
  by SOC;
run;

data work.r_soc;
  length ROW $200;
  merge work.tmp_soc work.socord;
  by SOC;
  TORD=1;
  PTORD=0;
  BLANK=0;
  ROW=SOC;
  keep SOCORD TORD PTORD BLANK ROW P L H A;
run;

proc sort data=work.wide(where=(LVL=3)) out=work.tmp_pt(keep=SOC PT P L H A);
  by SOC PT;
run;

data work.r_pt;
  length ROW $200;
  merge work.tmp_pt work.ptord(keep=SOC PT PTORD SOCORD);
  by SOC PT;
  TORD=2;
  BLANK=0;
  ROW='  ' || PT;
  keep SOCORD TORD PTORD BLANK ROW P L H A;
run;

data work.rows;
  set work.r_lead work.r_any work.r_blank work.r_soc work.r_pt;
run;

proc sort data=work.rows;
  by SOCORD TORD PTORD;
run;

/* ---------- display strings: n (xx.x) ---------- */
data work.rows2;
  set work.rows;
  KEY=1;
run;

proc sort data=work.rows2;
  by KEY;
run;

data work.display;
  length ROW $200 PLACEBO TRTLOW TRTHIGH OVERALL $40;
  merge work.den1 work.rows2;
  by KEY;
  array cnt{4} P L H A;
  array den{4} NPL NLOW NHIGH NALL;
  array txt{4} PLACEBO TRTLOW TRTHIGH OVERALL;
  do i=1 to 4;
    if BLANK=1 then txt{i}='';
    else do;
      if cnt{i}=. then cnt{i}=0;
      pct=cnt{i}/den{i}*100;
      txt{i}=strip(put(cnt{i},best12.)) || ' (' || strip(put(pct,5.1)) || ')';
    end;
  end;
  ORD=_N_;
  keep ROW PLACEBO TRTLOW TRTHIGH OVERALL NPL NLOW NHIGH NALL ORD;
run;

proc sort data=work.display out=work.display_s;
  by ORD;
run;

libname finalout xport '/work/output/data/final.xpt';

data finalout.final;
  set work.display_s;
  label ROW='System Organ Class / Preferred Term'
        PLACEBO='Placebo'
        TRTLOW='Xanomeline Low Dose'
        TRTHIGH='Xanomeline High Dose'
        OVERALL='Overall';
  keep ROW PLACEBO TRTLOW TRTHIGH OVERALL NPL NLOW NHIGH NALL ORD;
run;

libname finalout clear;

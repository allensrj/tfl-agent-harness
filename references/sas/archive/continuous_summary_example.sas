/* Table 14.1.3 Disease History - Intent-to-Treat Population */
libname adsllib '/work/input_file/Dataset';

/* ITT population, one record per subject */
data adsl0;
  set adsllib.adsl;
  if ITTFL='Y' and TRT01P ne ' ';
  keep USUBJID TRT01P DURDIS DURDSGR1;
run;

/* Treatment columns plus an Overall column (records duplicated under GRPC='A') */
data ana;
  length GRPC $1;
  set adsl0;
  if TRT01P='Placebo' then GRPC='P';
  else if TRT01P='Xanomeline Low Dose' then GRPC='L';
  else if TRT01P='Xanomeline High Dose' then GRPC='H';
  else delete;
  output;
  GRPC='A';
  output;
run;

/* Denominators: distinct ITT subjects per column (percent denominator) */
proc sort data=ana out=anau nodupkey;
  by GRPC USUBJID;
run;

proc freq data=anau noprint;
  tables GRPC / out=dens(keep=GRPC COUNT rename=(COUNT=DN));
run;

/* Continuous summary of non-missing DURDIS */
proc means data=ana nway noprint;
  class GRPC;
  var DURDIS;
  output out=stats(drop=_type_ _FREQ_) n=nn mean=mmean std=ssd median=mmed min=mmin max=mmax;
run;

/* Disease duration group counts */
proc freq data=ana noprint;
  tables GRPC*DURDSGR1 / out=cnt(drop=percent);
run;

data cnt2;
  length V $1;
  set cnt;
  if DURDSGR1='<12' then V='N';
  else if DURDSGR1='>=12' then V='M';
  else delete;
run;

proc sort data=cnt2; by GRPC V; run;

data cntw;
  set cnt2;
  by GRPC V;
  retain N M;
  if first.GRPC then do;
    N=0;
    M=0;
  end;
  if V='N' then N=COUNT;
  else M=COUNT;
  if last.GRPC then output;
  keep GRPC N M;
run;

proc sort data=stats; by GRPC; run;
proc sort data=cntw; by GRPC; run;
proc sort data=dens;  by GRPC; run;

data grpval;
  merge stats cntw dens;
  by GRPC;
  if missing(nn) then nn=0;
  if missing(N) then N=0;
  if missing(M) then M=0;
run;

/* Build one value per row per column */
data long;
  set grpval;
  length VAL $60;
  if DN>0 then do;
    pN=100*N/DN;
    pM=100*M/DN;
  end;
  else do;
    pN=0;
    pM=0;
  end;
  ORD=2;
  VAL=strip(put(nn,best12.));
  output;
  ORD=3;
  if nn>0 then VAL=strip(put(mmean,8.2)) || ' (' || strip(put(ssd,8.3)) || ')';
  else VAL='';
  output;
  ORD=4;
  if nn>0 then VAL=strip(put(mmed,8.2));
  else VAL='';
  output;
  ORD=5;
  if nn>0 then VAL=strip(put(mmin,8.1)) || ', ' || strip(put(mmax,8.1));
  else VAL='';
  output;
  ORD=8;
  VAL=strip(put(N,best12.)) || ' (' || strip(put(pN,5.1)) || ')';
  output;
  ORD=9;
  VAL=strip(put(M,best12.)) || ' (' || strip(put(pM,5.1)) || ')';
  output;
  keep GRPC ORD VAL;
run;

proc sort data=long; by ORD; run;
proc transpose data=long out=wide(drop=_name_);
  by ORD;
  id GRPC;
  var VAL;
run;

/* Row labels in display order */
data rows;
  length ROW $60;
  ORD=1; ROW='Duration of Disease (Months)'; output;
  ORD=2; ROW='  n'; output;
  ORD=3; ROW='  Mean (SD)'; output;
  ORD=4; ROW='  Median'; output;
  ORD=5; ROW='  Min, Max'; output;
  ORD=6; ROW=''; output;
  ORD=7; ROW='Duration of Disease Group - n (%)'; output;
  ORD=8; ROW='  <12 Months'; output;
  ORD=9; ROW='  >=12 Months'; output;
  keep ORD ROW;
run;

/* Constant denominator columns for the header N values */
proc transpose data=dens out=den2(drop=_name_);
  id GRPC;
  var DN;
run;

data den9;
  set den2(rename=(P=NPL L=NLOW H=NHIGH A=NALL));
  do ORD=1 to 9;
    output;
  end;
run;

proc sort data=rows;  by ORD; run;
proc sort data=wide;  by ORD; run;
proc sort data=den9;  by ORD; run;

data display;
  merge rows wide den9;
  by ORD;
  length PLACEBO TRTLOW TRTHIGH OVERALL $60;
  PLACEBO=P;
  TRTLOW=L;
  TRTHIGH=H;
  OVERALL=A;
  keep ORD ROW PLACEBO TRTLOW TRTHIGH OVERALL NPL NLOW NHIGH NALL;
run;

proc sort data=display; by ORD; run;

libname finalout xport '/work/output/data/final.xpt';
data finalout.final;
  set display;
run;
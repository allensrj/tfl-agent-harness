/* EFFICACY: independent Observed Case and LOCF descriptive tables.
   ACTOT and codes 1,2 are examples, not fixed requirements for other studies.
   SHAREDBase=Y implements the current approved common-baseline decision;
   for another study use its approved baseline definition. */
/* 1. Existing uploaded-dataset import. */
libname adam '/work/input_file/Dataset';

/*__COMMON_MACROS__*/
/*__LONGITUDINAL_MACROS__*/

/* 3. Efficacy population, planned treatment as specified for this example. */
data work.groups;
  GRP=1; TRTCODE=1; output;
  GRP=2; TRTCODE=2; output;
  GRP=3; TRTCODE=.; output;
run;
%tfl_population(data=adam.adsl,groups=work.groups,flag=EFFFL,trt=TRT01PN,overall=3);

/* 4. Header N remains the ADSL efficacy population for both methods. */
%tfl_header;

/* Replace these example visit codes with the exact required planned visits. */
data work.visits;
  length VLABEL $200;
  SEQ=1; AVISITN=0; VLABEL='Baseline'; ISBASE=1; output;
  SEQ=2; AVISITN=8; VLABEL='Week 8'; ISBASE=0; output;
  SEQ=3; AVISITN=16; VLABEL='Week 16'; ISBASE=0; output;
run;
/* 5-6. Each method is actually computed; use unique XPORT LIBREFs. */
%tfl_longitudinal(domain=adadas,param=ACTOT,paramlabel=ADAS-Cog Total Score,
                  method=OC,sharedbase=Y,mem=ocout,xpt=final.xpt);
%tfl_longitudinal(domain=adadas,param=ACTOT,paramlabel=ADAS-Cog Total Score,
                  method=LOCF,sharedbase=Y,mem=lfout,xpt=locf.xpt);

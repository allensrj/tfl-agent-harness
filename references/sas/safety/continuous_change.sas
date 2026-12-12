/* SAFETY: continuous value and change from baseline by planned visit.
   ADVS / SYSBP and codes 1,2 are examples. Adapt to ADLB/ADEG/ADFT etc.
   The actual visit list must come from Shell/Tracker/analysis_catalog. */
/* 1. Existing uploaded-dataset import. */
libname adam '/work/input_file/Dataset';

/*__COMMON_MACROS__*/
/*__LONGITUDINAL_MACROS__*/

/* 3. Safety population, actual treatment for safety analysis. */
data work.groups;
  GRP=1; TRTCODE=1; output;
  GRP=2; TRTCODE=2; output;
  GRP=3; TRTCODE=.; output;
run;
%tfl_population(data=adam.adsl,groups=work.groups,flag=SAFFL,trt=TRT01AN,overall=3);

/* 4. Header N from ADSL, not the count of non-missing measurements. */
%tfl_header;

/* Planned frame: zero-count visits remain; EOT is included when specified. */
data work.visits;
  length VLABEL $200;
  SEQ=1; AVISITN=0; VLABEL='Baseline'; ISBASE=1; output;
  SEQ=2; AVISITN=8; VLABEL='Week 8'; ISBASE=0; output;
  SEQ=3; AVISITN=16; VLABEL='Week 16'; ISBASE=0; output;
run;
/* 5-6. The macro reads ADVS, filters OC, summarizes and exports FINAL. */
%tfl_longitudinal(domain=advs,param=SYSBP,paramlabel=Systolic Blood Pressure,
                  method=OC,sharedbase=N,mem=finalout,xpt=final.xpt);

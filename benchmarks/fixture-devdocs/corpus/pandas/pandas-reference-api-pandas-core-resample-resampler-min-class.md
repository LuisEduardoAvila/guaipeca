## pandas.reference.api.pandas.core.resample.resampler.min

pandas.core.resample.Resampler.min   Resampler.min(_method='min', min_count=0, *args, **kwargs)[source]
 
Compute min of group values.  Parameters 
 
numeric_only:bool, default False


Include only float, int, boolean columns. If None, will attempt to use everything, then use only numeric data.  
min_count:int, default -1


The required number of valid values to perform the operation. If fewer than min_count non-NA values are present the result will be NA.    Returns 
 Series or DataFrame

Computed min of values within each group.
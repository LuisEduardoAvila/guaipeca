## pandas.reference.api.pandas.core.resample.resampler.asfreq

pandas.core.resample.Resampler.asfreq   Resampler.asfreq(fill_value=None)[source]
 
Return the values at the new freq, essentially a reindex.  Parameters 
 
fill_value:scalar, optional


Value to use for missing values, applied during upsampling (note this does not fill NaNs that already were present).    Returns 
 DataFrame or Series

Values at the specified freq.      See also  Series.asfreq

Convert TimeSeries to specified frequency.  DataFrame.asfreq

Convert TimeSeries to specified frequency.
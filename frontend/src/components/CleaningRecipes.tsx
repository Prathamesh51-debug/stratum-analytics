import { useEffect, useState } from 'react'
import { client, errorText } from '../services/api'
import type { CleaningEntry } from '../types'
import { Dialog } from './Dialog'
import { ResultView } from './BusinessWorkspace'

type Recipe = { id: string; name: string; revision?: number; steps: { operation: string; column?: string; dtype?: string; method?: string }[] }
export function CleaningRecipes({ datasetId, history, onApplied }: { datasetId: string; history: CleaningEntry[]; onApplied: () => void }) {
  const [recipes, setRecipes] = useState<Recipe[]>([])
  const [selected, setSelected] = useState('')
  const [name, setName] = useState('Monthly preparation')
  const [preview, setPreview] = useState<Record<string, unknown>>()
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)
  const [editing, setEditing] = useState<Recipe>(), [deletingRecipe, setDeletingRecipe] = useState<Recipe>()
  async function refresh() { try { setRecipes((await client.get<Recipe[]>('/recipes')).data) } catch (failure) { setError(errorText(failure)) } }
  useEffect(() => { void refresh() }, [])
  useEffect(() => { setPreview(undefined) }, [datasetId, history, selected])
  const recipe = recipes.find(item => item.id === selected)
  const steps = history.filter(entry => !entry.undone && entry.operation !== 'recipe').map(entry => ({ operation: entry.operation, column: entry.column, method: entry.method ?? 'iqr', dtype: entry.dtype ?? 'number' }))
  return <section className="recipe-panel" aria-label="Cleaning recipes"><h3>Reusable cleaning recipes</h3><p className="muted">Save the applied cleaning steps, preview them on another dataset, then confirm. Applying a recipe creates one undoable change.</p>
    {error && <p className="notice error" role="alert">{error}</p>}{notice && <p className="notice success" role="status">{notice}</p>}
    <div className="tool-form"><label>Recipe name<input value={name} maxLength={100} onChange={event => setName(event.target.value)} /></label><button disabled={busy || !steps.length || !name.trim()} onClick={async () => {
      setBusy(true); setError('')
      try { const response = await client.post<Recipe>('/recipes', { name: name.trim(), steps }); await refresh(); setSelected(response.data.id); setNotice('Cleaning recipe saved.') }
      catch (failure) { setError(errorText(failure)) } finally { setBusy(false) }
    }}>Save applied steps as recipe</button><label>Saved recipe<select aria-label="Saved recipe" value={selected} onChange={event => setSelected(event.target.value)} disabled={busy}><option value="">Choose recipe</option>{recipes.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label><button disabled={busy || !selected} onClick={async () => {
      setBusy(true); setError(''); setNotice(''); setPreview(undefined)
      try { setPreview((await client.post(`/recipes/${selected}/preview`, { dataset_id: datasetId })).data) }
      catch (failure) { setError(errorText(failure)) } finally { setBusy(false) }
    }}>Preview recipe changes</button></div>
    {recipe && <p className="field-hint">{recipe.steps.length} steps: {recipe.steps.map(step => `${step.operation.replaceAll('_', ' ')}${step.column ? ` (${step.column})` : ''}`).join('; ')}. Column names must match the target dataset.</p>}
    {recipe && <div className="inline-actions"><button disabled={busy} onClick={()=>{setPreview(undefined);setEditing({...recipe,steps:recipe.steps.map(step=>({...step}))})}}>Edit selected recipe</button><button className="danger-text" disabled={busy} onClick={()=>setDeletingRecipe(recipe)}>Delete selected recipe</button></div>}
    {editing && <Dialog title="Edit cleaning recipe" onClose={()=>{if(!busy)setEditing(undefined)}}><fieldset className="workspace-controls" disabled={busy}><label>Edited recipe name<input required maxLength={100} value={editing.name} onChange={event=>setEditing({...editing,name:event.target.value})} /></label>{editing.steps.map((step,index)=><div className="tool-form acceptance-row" key={index}><label>Step {index+1} operation<select aria-label={`Step ${index+1} operation`} value={step.operation} onChange={event=>setEditing({...editing,steps:editing.steps.map((value,i)=>i===index?{...value,operation:event.target.value}:value)})}>{['duplicates','drop_missing','mean','median','mode','cap_outliers','drop_outliers','convert'].map(operation=><option key={operation} value={operation}>{operation.replaceAll('_',' ')}</option>)}</select></label>{step.operation!=='duplicates'&&<label>Step {index+1} column<input value={step.column??''} onChange={event=>setEditing({...editing,steps:editing.steps.map((value,i)=>i===index?{...value,column:event.target.value||undefined}:value)})} /></label>}{step.operation==='convert'&&<label>Step {index+1} type<select value={step.dtype??'number'} onChange={event=>setEditing({...editing,steps:editing.steps.map((value,i)=>i===index?{...value,dtype:event.target.value}:value)})}><option value="number">Number</option><option value="text">Text</option><option value="date">Date</option></select></label>}{step.operation.endsWith('outliers')&&<label>Step {index+1} method<select value={step.method??'iqr'} onChange={event=>setEditing({...editing,steps:editing.steps.map((value,i)=>i===index?{...value,method:event.target.value}:value)})}><option value="iqr">IQR</option><option value="zscore">Z-score</option></select></label>}<button disabled={editing.steps.length===1} onClick={()=>setEditing({...editing,steps:editing.steps.filter((_,i)=>i!==index)})}>Remove step {index+1}</button></div>)}<div className="dialog-actions"><button disabled={editing.steps.length>=20} onClick={()=>setEditing({...editing,steps:[...editing.steps,{operation:'duplicates'}]})}>Add step</button><button className="primary" disabled={!editing.name.trim()} onClick={async()=>{setBusy(true);setError('');try{await client.put(`/recipes/${editing.id}`,{name:editing.name,steps:editing.steps,expected_revision:editing.revision??1});await refresh();setPreview(undefined);setEditing(undefined);setNotice('Recipe revision saved. Applied historical snapshots are preserved.')}catch(failure){setError(errorText(failure))}finally{setBusy(false)}}}>Save recipe revision</button></div></fieldset></Dialog>}
    {deletingRecipe && <Dialog title="Delete cleaning recipe?" onClose={()=>{if(!busy)setDeletingRecipe(undefined)}}><p>Delete {deletingRecipe.name}? Applied history snapshots remain available.</p><div className="dialog-actions"><button disabled={busy} onClick={()=>setDeletingRecipe(undefined)}>Cancel</button><button disabled={busy} onClick={async()=>{setBusy(true);setError('');try{await client.delete(`/recipes/${deletingRecipe.id}`,{params:{expected_revision:deletingRecipe.revision??1}});setSelected('');setPreview(undefined);setDeletingRecipe(undefined);await refresh();setNotice('Reusable recipe deleted; history preserved.')}catch(failure){setError(errorText(failure))}finally{setBusy(false)}}}>Confirm recipe deletion</button></div></Dialog>}
    {preview && <div className="analysis-result"><ResultView value={preview} /><button className="primary" disabled={busy} onClick={async () => {
      setBusy(true); setError('')
      try { await client.post(`/recipes/${selected}/apply`, { dataset_id: datasetId, expected_version: preview.version, expected_recipe_revision: preview.recipe_revision, confirmed: true }); setPreview(undefined); setNotice('Recipe applied. You can undo it from cleaning history.'); onApplied() }
      catch (failure) { setError(errorText(failure)) } finally { setBusy(false) }
    }}>Confirm and apply recipe</button></div>}
  </section>
}

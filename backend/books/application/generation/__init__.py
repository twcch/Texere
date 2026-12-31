"""章節生成的應用流程。

plan     這一次怎麼寫、預扣多少、交給模型的指示
claim    章節的生成權，以及失敗時把章節放回原樣
writing  逐輪向模型要字：自動續寫與依節拍分段
session  串流、結算與各種收場
"""
from .plan import GenerationRejected, plan_generation
from .session import ChapterGeneration, start_generation

__all__ = ["ChapterGeneration", "GenerationRejected", "plan_generation", "start_generation"]
